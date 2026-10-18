# Основные команды проекта (Linux/macOS/WSL). В Windows без make — см. README.
COMPOSE = docker compose

.PHONY: up run ingest status db-shell down clean

up:            ## поднять БД
	$(COMPOSE) up -d db

run: up        ## полный цикл загрузки
	$(COMPOSE) run --rm pipeline run

ingest: up     ## только загрузка источников (пример: make ingest S=open_meteo)
	$(COMPOSE) run --rm pipeline ingest $(if $(S),-s $(S),)

status:        ## последние записи журнала загрузок
	$(COMPOSE) run --rm pipeline status

db-shell:      ## консоль psql
	$(COMPOSE) exec db psql -U pas -d pas

down:
	$(COMPOSE) down

clean:         ## удалить БД и выгрузки (полный сброс)
	$(COMPOSE) down -v
	rm -rf data/landing/*
