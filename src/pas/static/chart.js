
const data = JSON.parse(document.querySelector("#match-data").textContent);
const canvas = document.querySelector("#match-chart");

function draw() {
  const width = canvas.clientWidth;
  const height = 230;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  canvas.style.height = height + "px";
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.font = "11px system-ui";
  const bottom = 201;
  const top = 14;
  const left = 48;
  const step = (width - left - 8) / data.length;
  const amount = Math.ceil(Math.max(...data.map(row => Math.max(row.forecast, row.actual ?? 0))) / 10000) * 10000;
  const y = value => bottom - value / amount * (bottom - top);
  ctx.textAlign = "right";
  for (let index = 0; index <= 4; index++) {
    const value = amount * index / 4;
    ctx.fillStyle = "#49626a";
    ctx.fillText(value.toLocaleString("ru-RU"), left - 5, y(value) + 4);
    ctx.strokeStyle = "#dce7e7";
    ctx.beginPath();
    ctx.moveTo(left, y(value));
    ctx.lineTo(width - 8, y(value));
    ctx.stroke();
  }
  const bar = Math.min(35, step * 0.28);
  const tick = Math.max(1, Math.ceil(90 / step));
  ctx.textAlign = "center";
  data.forEach((row, index) => {
    const x = left + step * (index + 0.5);
    ctx.fillStyle = "#168778";
    ctx.fillRect(x - (row.actual === null ? bar / 2 : bar), y(row.forecast), bar, bottom - y(row.forecast));
    if (row.actual !== null) {
      ctx.fillStyle = "#7897a8";
      ctx.fillRect(x + 1, y(row.actual), bar, bottom - y(row.actual));
    }
    if (index % tick === 0 && x >= left + 16 && x <= width - 18) {
      ctx.fillStyle = "#49626a";
      ctx.fillText(row.label.split(" ")[0], x, bottom + 16);
    }
  });
}
new ResizeObserver(draw).observe(canvas);
