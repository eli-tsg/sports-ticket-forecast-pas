
"""Локальное приложение для предметной и операционной аналитики."""
import datetime as dt

from flask import Flask, render_template, request

from . import db


def _date_arg(name):
    try:
        return dt.date.fromisoformat(request.args.get(name, ""))
    except ValueError:
        return None


def create_app(cfg):
    app = Flask(__name__)
    url = cfg["database"]["url"]

    @app.template_filter("number")
    def number(value):
        return "—" if value is None else f"{value:,}".replace(",", " ")

    @app.get("/")
    def subject():
        club = request.args.get("club", "")
        season = request.args.get("season", "")
        mode = request.args.get("mode")
        model = request.args.get("model", "")
        start, end = _date_arg("start"), _date_arg("end")
        with db.connect(url) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            metrics = db.fetch_dicts(conn, "SELECT * FROM mart.model_metrics ORDER BY mae")
            if mode not in {"upcoming", "backtest"}:
                (has_upcoming,), = db.fetch_all(conn, "SELECT EXISTS (SELECT FROM mart.prediction WHERE evaluation='upcoming')")
                mode = "upcoming" if has_upcoming else "backtest"
            if model not in {r["model"] for r in metrics}:
                model = metrics[0]["model"] if metrics else ""
            clubs = [v for v, in db.fetch_all(conn, "SELECT DISTINCT home FROM mart.match_sales ORDER BY home")]
            seasons = [v for v, in db.fetch_all(conn, "SELECT DISTINCT season FROM mart.match_sales ORDER BY season DESC")]
            rows = db.fetch_dicts(conn, """
                SELECT s.*, p.predicted, p.actual, p.cutoff, p.as_of
                FROM mart.prediction p JOIN mart.match_sales s USING (match_id)
                WHERE p.evaluation = %(mode)s AND p.model = %(model)s
                  AND (%(club)s = '' OR s.home = %(club)s)
                  AND (%(season)s = '' OR s.season = %(season)s)
                  AND (%(start)s::date IS NULL OR s.match_date >= %(start)s::date)
                  AND (%(end)s::date IS NULL OR s.match_date <= %(end)s::date)
                ORDER BY s.match_date, s.home
            """, {"mode": mode, "model": model, "club": club, "season": season, "start": start, "end": end})
            (as_of,), = db.fetch_all(conn, "SELECT max(as_of) FROM mart.publication")
            (history_size,), = db.fetch_all(conn, "SELECT count(*) FROM mart.match_sales WHERE played AND sales_rows > 0")
        chart = [{"label": f"{r['match_date']:%d.%m} {r['home']}", "forecast": r["predicted"],
                  "actual": r["actual"]} for r in rows[:36]]
        return render_template("subject.html", rows=rows, metrics=metrics, chart=chart, as_of=as_of,
                               clubs=clubs, seasons=seasons, selected_club=club, selected_season=season,
                               selected_model=model, mode=mode, start=start, end=end,
                               history_size=history_size, predicted_total=sum(r["predicted"] for r in rows))

    @app.get("/operations")
    def operations():
        source = request.args.get("source", "")
        status = request.args.get("status", "")
        with db.connect(url) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            sources = [v for v, in db.fetch_all(conn, "SELECT DISTINCT source FROM meta.load_log ORDER BY source")]
            runs = db.fetch_dicts(conn, """
                SELECT run_id, command, status, started_at, finished_at, message
                FROM meta.pipeline_run ORDER BY started_at DESC LIMIT 12
            """)
            loads = db.fetch_dicts(conn, """
                SELECT * FROM meta.load_log
                WHERE (%s = '' OR source = %s) AND (%s = '' OR status = %s)
                ORDER BY load_id DESC LIMIT 60
            """, (source, source, status, status))
            quality = db.fetch_dicts(conn, """
                SELECT rule, checked, issues, detail
                FROM meta.quality_result WHERE run_id = (
                    SELECT q.run_id FROM meta.quality_result q JOIN meta.pipeline_run p USING (run_id)
                    ORDER BY p.started_at DESC LIMIT 1
                )
                ORDER BY issues DESC, rule
            """)
            rejects = db.fetch_dicts(conn, """
                SELECT j.rule, r.file_name, r.line_no, r.home_club, r.tickets, r.unit_price
                FROM core.ticket_reject j JOIN raw.ticket_sales r ON r.id = j.raw_id
                ORDER BY r.id DESC LIMIT 12
            """)
        return render_template("operations.html", sources=sources, runs=runs, loads=loads,
                               quality=quality, rejects=rejects, selected_source=source, selected_status=status)

    @app.get("/lineage")
    def lineage():
        match_id = request.args.get("match", "")
        with db.connect(url) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            match = db.fetch_dicts(conn, "SELECT * FROM mart.match_sales WHERE match_id = %s", (match_id,))
            used = db.fetch_dicts(conn, """
                SELECT l.* FROM mart.ticket_lineage l
                WHERE l.match_id = %s AND l.sale_date < coalesce(
                    (SELECT p.as_of FROM mart.publication p), DATE '9999-12-31')
                ORDER BY l.sale_date DESC, l.line_no LIMIT 50
            """, (match_id,))
        return render_template("lineage.html", match=match[0] if match else None, rows=used), 200 if match else 404

    return app
