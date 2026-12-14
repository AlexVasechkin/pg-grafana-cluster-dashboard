#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Генератор grafana/dashboards/pg-tables.json — дашборд «Обслуживание» на ШТАТНЫХ
метриках postgres_exporter (pg_*) и штатных метках (datname / schemaname / relname /
indexrelname / queryid).

Запуск:  python3 scripts/gen-pg-tables.py
Требуется: экспортёр с включёнными коллекторами
  stat_user_tables, statio_user_tables, statio_user_indexes,
  stat_database, database, locks, stat_statements, long_running_transactions
"""
import io, json, os

DS = {"type": "prometheus", "uid": "${ds}"}
INST = 'instance="$instance"'
DB = 'instance="$instance", datname="$datname"'
TBL = 'instance="$instance", datname="$datname", schemaname=~"$schemaname"'
ONE = 'instance="$instance", datname="$datname", schemaname=~"$schemaname", relname="$relname"'
IDX = 'instance="$instance", schemaname=~"$schemaname"'          # statio_user_indexes без datname!
IDXONE = 'instance="$instance", schemaname=~"$schemaname", relname="$relname"'
RI = "$__rate_interval"

panels, _id, DROP = [], [0], ["Time", "job", "instance", "ha", "pg_cluster", "node", "server",
                              "datid", "datname", "__name__"] + ["Time %d" % i for i in range(1, 9)]
def nid():
    _id[0] += 1
    return _id[0]

def targets(specs, table=False):
    out = []
    for i, sp in enumerate(specs):
        t = {"datasource": DS, "expr": sp[0], "refId": chr(ord("A") + i)}
        if table:
            t.update({"format": "table", "instant": True})
        else:
            t["legendFormat"] = sp[1] if len(sp) > 1 else ""
        out.append(t)
    return out

def row(title, y):
    panels.append({"type": "row", "id": nid(), "title": title, "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
    return y + 1

def limit_ov(name):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                           {"id": "custom.fillOpacity", "value": 0},
                           {"id": "custom.lineWidth", "value": 2},
                           {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}

def ts(title, specs, x, y, w=8, h=7, unit="short", desc="", minv=0, maxv=None,
       stack=False, legend_table=False, overrides=None):
    p = {"type": "timeseries", "id": nid(), "title": title, "datasource": DS, "description": desc,
         "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets(specs),
         "fieldConfig": {"defaults": {"unit": unit, "min": minv,
             "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 8,
                        "showPoints": "never", "spanNulls": True,
                        "stacking": {"mode": "normal" if stack else "none", "group": "A"}}},
             "overrides": overrides or []},
         "options": {"legend": {"displayMode": "table" if legend_table else "list",
                                "placement": "bottom",
                                "calcs": ["lastNotNull", "max"] if legend_table else []},
                     "tooltip": {"mode": "multi", "sort": "desc"}}}
    if maxv is not None:
        p["fieldConfig"]["defaults"]["max"] = maxv
    panels.append(p)

def stat(title, expr, x, y, w=3, h=4, unit="short", desc="", steps=None, dec=None, mappings=None):
    panels.append({"type": "stat", "id": nid(), "title": title, "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets([(expr, "")]),
        "fieldConfig": {"defaults": {"unit": unit, "decimals": dec, "mappings": mappings or [],
            "thresholds": {"mode": "absolute", "steps": steps or [{"color": "text", "value": None}]}},
            "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "none", "textMode": "auto"}})

def bargauge(title, expr, x, y, w=8, h=7, unit="percent", maxv=100, desc="", steps=None, legend="{{relname}}"):
    panels.append({"type": "bargauge", "id": nid(), "title": title, "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets([(expr, legend)]),
        "fieldConfig": {"defaults": {"unit": unit, "min": 0, "max": maxv,
            "thresholds": {"mode": "absolute", "steps": steps or [
                {"color": "green", "value": None}, {"color": "orange", "value": 20},
                {"color": "red", "value": 50}]}}, "overrides": []},
        "options": {"displayMode": "gradient", "orientation": "horizontal", "showUnfilled": True,
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}})

def table(title, exprs, x, y, renames, w=12, h=8, byField=None, overrides=None, desc="", order=None):
    excl = {k: True for k in DROP if k not in renames}
    trs = [{"id": "joinByField", "options": {"byField": byField, "mode": "outer"}} if byField
           else {"id": "merge", "options": {}}]
    org = {"renameByName": renames, "excludeByName": excl, "indexByName": {}}
    if order:
        org["indexByName"] = {k: i for i, k in enumerate(order)}
    trs.append({"id": "organize", "options": org})
    panels.append({"type": "table", "id": nid(), "title": title, "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets([(e,) for e in exprs], table=True),
        "transformations": trs,
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
                        "overrides": overrides or []},
        "options": {"showHeader": True, "cellHeight": "sm",
                    "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""}}})

def ov(field, props):
    return {"matcher": {"id": "byName", "options": field}, "properties": props}

NEVER = [{"id": "mappings", "value": [{"type": "value", "options": {"0": {"text": "никогда", "color": "red", "index": 0}}}]},
         {"id": "unit", "value": "dateTimeAsIso"}]
GREEN_RED = [{"color": "green", "value": None}, {"color": "orange", "value": 70}, {"color": "red", "value": 85}]
RED_GT0 = [{"color": "green", "value": None}, {"color": "red", "value": 1}]

y = 0

# ======================= 0. ОБЗОР БД =======================================
y = row("0. Обзор БД $datname на $instance", y)
stat("Размер БД", 'pg_database_size_bytes{%s}' % DB, 0, y, unit="bytes",
     desc="pg_database_size_bytes — единственная штатная метрика размера на уровне БД [M40]")
stat("Соединений к БД", 'pg_stat_database_numbackends{%s}' % DB, 3, y)
stat("Cache hit, %", '100 * rate(pg_stat_database_blks_hit{%s}[%s]) / clamp_min('
     'rate(pg_stat_database_blks_hit{%s}[%s]) + rate(pg_stat_database_blks_read{%s}[%s]), 0.001)'
     % (DB, RI, DB, RI, DB, RI), 6, y, unit="percent", dec=1,
     desc="Считается по скорости, а не по накопленным счётчикам: иначе показывает среднее за всю жизнь статистики",
     steps=[{"color": "red", "value": None}, {"color": "orange", "value": 90}, {"color": "green", "value": 95}])
stat("Deadlock'ов за сутки", 'increase(pg_stat_database_deadlocks{%s}[24h])' % DB, 9, y, steps=RED_GT0)
stat("Долгих транзакций", 'pg_long_running_transactions{%s}' % INST, 12, y, steps=RED_GT0,
     desc="Коллектор long_running_transactions; порог «долгой» задан внутри экспортёра [M29]")
stat("Возраст старейшей транзакции", '(time() - pg_long_running_transactions_oldest_timestamp_seconds{%s}) '
     'and (pg_long_running_transactions{%s} > 0)' % (INST, INST), 15, y, unit="s",
     desc="Без условия > 0 метрика при отсутствии долгих транзакций даёт возраст от epoch [M29]",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 300}, {"color": "red", "value": 3600}])
stat("Блокировок (всех режимов)", 'sum(pg_locks_count{%s})' % DB, 18, y,
     desc="⚠️ Штатный коллектор locks НЕ разделяет granted/waiting — очередь блокировок из него не видна")
stat("Активных бэкендов", 'sum(pg_stat_activity_count{%s, state="active"})' % DB, 21, y)
y += 4
ts("TPS с разбивкой по результату", [
    ('rate(pg_stat_database_xact_commit{%s}[%s])' % (DB, RI), "commit/с"),
    ('rate(pg_stat_database_xact_rollback{%s}[%s])' % (DB, RI), "rollback/с")],
   0, y, w=8, desc="pg_stat_database_xact_* — штатные счётчики транзакций [M28]")
ts("Rollback ratio, %", [
    ('100 * rate(pg_stat_database_xact_rollback{%s}[%s]) / clamp_min('
     'rate(pg_stat_database_xact_commit{%s}[%s]) + rate(pg_stat_database_xact_rollback{%s}[%s]), 0.0001)'
     % (DB, RI, DB, RI, DB, RI), "откатов, %")],
   8, y, w=8, unit="percent", desc="Всплеск = ошибки приложения [M28]")
ts("Temp-файлы: спиллы на диск", [
    ('rate(pg_stat_database_temp_bytes{%s}[%s])' % (DB, RI), "байт/с"),
    ('rate(pg_stat_database_temp_files{%s}[%s])' % (DB, RI), "файлов/с")],
   16, y, w=8, unit="Bps", desc="Не хватает work_mem — планы деградируют [M21]")
y += 7
ts("Сессии по состояниям", [('sum by (state) (pg_stat_activity_count{%s})' % DB, "{{state}}")],
   0, y, w=8, stack=True, desc="pg_stat_activity_count{state}: растущий idle in transaction держит xmin")
ts("Блокировки по режимам", [('sum by (mode) (pg_locks_count{%s})' % DB, "{{mode}}")],
   8, y, w=8, stack=True,
   desc="Разрез по mode есть, разделения granted/waiting в штатном коллекторе нет — "
        "всплеск AccessExclusiveLock означает DDL или VACUUM FULL")
ts("Блочный ввод-вывод БД", [
    ('rate(pg_stat_database_blks_read{%s}[%s])' % (DB, RI), "блоков с диска/с"),
    ('rate(pg_stat_database_blks_hit{%s}[%s])' % (DB, RI), "блоков из кэша/с")],
   16, y, w=8, desc="Абсолютные скорости рядом с cache hit: 99 % при 100k блоков/с — это уже нагрузка на диск")
y += 7

# ======================= 1. ТАБЛИЦЫ — ОБЗОР ================================
y = row("1. Таблицы — обзор ($datname, схемы: $schemaname)", y)
table("Топ таблиц: размер, вакуум, анализ",
      ['sum by (relname) (topk(20, pg_stat_user_tables_size_bytes{%s}))' % TBL,
       'sum by (relname) (pg_stat_user_tables_n_live_tup{%s})' % TBL,
       'sum by (relname) (pg_stat_user_tables_n_dead_tup{%s})' % TBL,
       'sum by (relname) (pg_stat_user_tables_n_mod_since_analyze{%s})' % TBL,
       '1000 * sum by (relname) (pg_stat_user_tables_last_autovacuum{%s})' % TBL,
       '1000 * sum by (relname) (pg_stat_user_tables_last_autoanalyze{%s})' % TBL],
      0, y, {"relname": "Таблица", "Value #A": "Размер", "Value #B": "Живых строк",
             "Value #C": "Мёртвых строк", "Value #D": "Изменено с анализа",
             "Value #E": "Посл. autovacuum", "Value #F": "Посл. autoanalyze"},
      w=14, h=9, byField="relname",
      desc="Штатные метрики дают и размер (pg_stat_user_tables_size_bytes), и возраст обслуживания, "
           "и n_mod_since_analyze — последнего в кастомном наборе не было [M40 M36]",
      overrides=[ov("Размер", [{"id": "unit", "value": "bytes"}]),
                 ov("Посл. autovacuum", NEVER), ov("Посл. autoanalyze", NEVER),
                 ov("Мёртвых строк", [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                      {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                          {"color": "text", "value": None}, {"color": "orange", "value": 100000}]}}])])
bargauge("Топ по доле мёртвых строк, %",
         'topk(15, 100 * pg_stat_user_tables_n_dead_tup{%s} / clamp_min(pg_stat_user_tables_n_live_tup{%s}, 1))' % (TBL, TBL),
         14, y, w=10, h=9,
         desc="Кандидаты на разбор вакуума. Штатных метрик bloat нет — это ближайший доступный признак")
y += 9
bargauge("Изменено с последнего анализа, % строк",
         'topk(15, 100 * pg_stat_user_tables_n_mod_since_analyze{%s} / clamp_min(pg_stat_user_tables_n_live_tup{%s}, 1))' % (TBL, TBL),
         0, y, w=8, desc="Прямой признак устаревшей статистики: именно это сравнивает autoanalyze "
                         "со своим порогом (scale_factor × строк + threshold) [M36]")
ts("Размер таблиц (топ-10)", [('topk(10, pg_stat_user_tables_size_bytes{%s})' % TBL, "{{schemaname}}.{{relname}}")],
   8, y, w=8, unit="bytes", desc="pg_total_relation_size: heap + индексы + toast [M40]")
ts("Seq scan /с (топ-10)", [('topk(10, rate(pg_stat_user_tables_seq_scan{%s}[%s]))' % (TBL, RI),
                             "{{schemaname}}.{{relname}}")],
   16, y, w=8, desc="Большая таблица с постоянными seq scan — кандидат на индекс")
y += 7

# ======================= 2. ТАБЛИЦА $relname ===============================
y = row("2. Таблица $relname", y)
ts("Размер ($relname)", [('pg_stat_user_tables_size_bytes{%s}' % ONE, "размер")],
   0, y, w=8, unit="bytes", desc="[M40]")
ts("Строки: живые и мёртвые ($relname)", [
    ('pg_stat_user_tables_n_live_tup{%s}' % ONE, "живые"),
    ('pg_stat_user_tables_n_dead_tup{%s}' % ONE, "мёртвые")],
   8, y, w=8, desc="Разрыв между ними растёт — вакуум не успевает")
ts("Изменено с анализа против порога autoanalyze ($relname)", [
    ('pg_stat_user_tables_n_mod_since_analyze{%s}' % ONE, "изменено строк"),
    ('scalar(pg_settings_autovacuum_analyze_threshold{%s}) + '
     'scalar(pg_settings_autovacuum_analyze_scale_factor{%s}) * pg_stat_user_tables_n_live_tup{%s}'
     % (INST, INST, ONE), "порог autoanalyze (полка)")],
   16, y, w=8, overrides=[limit_ov("порог autoanalyze (полка)")],
   desc="Полка = autovacuum_analyze_threshold + autovacuum_analyze_scale_factor × живых строк "
        "(берётся из pg_settings_*). Пересечение = autoanalyze должен сработать; если не срабатывает — "
        "смотреть per-table storage parameters и загрузку воркеров [M36]")
y += 7
stat("С последнего autoanalyze", '(time() - pg_stat_user_tables_last_autoanalyze{%s}) '
     'and (pg_stat_user_tables_last_autoanalyze{%s} > 0)' % (ONE, ONE), 0, y, w=4, unit="s",
     desc="Условие > 0 обязательно: у таблицы, которую не анализировали ни разу, метрика равна 0 [M36]",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 86400}, {"color": "red", "value": 604800}])
stat("С последнего autovacuum", '(time() - pg_stat_user_tables_last_autovacuum{%s}) '
     'and (pg_stat_user_tables_last_autovacuum{%s} > 0)' % (ONE, ONE), 4, y, w=4, unit="s",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 86400}, {"color": "red", "value": 604800}])
stat("Вакуумов всего", 'pg_stat_user_tables_autovacuum_count{%s} + pg_stat_user_tables_vacuum_count{%s}' % (ONE, ONE), 8, y, w=4)
stat("Анализов всего", 'pg_stat_user_tables_autoanalyze_count{%s} + pg_stat_user_tables_analyze_count{%s}' % (ONE, ONE), 12, y, w=4)
stat("HOT-обновлений, %", '100 * rate(pg_stat_user_tables_n_tup_hot_upd{%s}[%s]) / '
     'clamp_min(rate(pg_stat_user_tables_n_tup_upd{%s}[%s]), 0.0001)' % (ONE, RI, ONE, RI), 16, y, w=4,
     unit="percent", dec=0, desc="Низкий HOT при активных UPDATE = правятся индексируемые колонки, "
                                 "каждый UPDATE тянет запись в индексы",
     steps=[{"color": "red", "value": None}, {"color": "orange", "value": 50}, {"color": "green", "value": 80}])
stat("Cache hit таблицы, %", '100 * rate(pg_statio_user_tables_heap_blocks_hit{%s}[%s]) / clamp_min('
     'rate(pg_statio_user_tables_heap_blocks_hit{%s}[%s]) + '
     'rate(pg_statio_user_tables_heap_blocks_read{%s}[%s]), 0.001)' % (IDXONE, RI, IDXONE, RI, IDXONE, RI),
     20, y, w=4, unit="percent", dec=1, desc="pg_statio_user_tables — блочная статистика именно этой таблицы")
y += 4
ts("Tuple-операции /с ($relname)", [
    ('rate(pg_stat_user_tables_n_tup_ins{%s}[%s])' % (ONE, RI), "insert"),
    ('rate(pg_stat_user_tables_n_tup_upd{%s}[%s])' % (ONE, RI), "update"),
    ('rate(pg_stat_user_tables_n_tup_del{%s}[%s])' % (ONE, RI), "delete"),
    ('rate(pg_stat_user_tables_n_tup_hot_upd{%s}[%s])' % (ONE, RI), "HOT update")],
   0, y, w=8, desc="Профиль записи: на чём именно работает вакуум")
ts("Сканы /с ($relname)", [
    ('rate(pg_stat_user_tables_seq_scan{%s}[%s])' % (ONE, RI), "seq scan"),
    ('rate(pg_stat_user_tables_idx_scan{%s}[%s])' % (ONE, RI), "index scan")],
   8, y, w=8, desc="Штатные метрики дают idx_scan на уровне ТАБЛИЦЫ; по отдельным индексам его нет")
ts("Прочитано строк /с ($relname)", [
    ('rate(pg_stat_user_tables_seq_tup_read{%s}[%s])' % (ONE, RI), "через seq scan"),
    ('rate(pg_stat_user_tables_idx_tup_fetch{%s}[%s])' % (ONE, RI), "через индекс")],
   16, y, w=8, desc="Много строк через seq scan при наличии индексов — проблема плана или статистики")
y += 7

# ======================= 3. ИНДЕКСЫ ========================================
y = row("3. Индексы (блочный ввод-вывод, схемы: $schemaname)", y)
table("Активность индексов",
      ['sum by (relname, indexrelname) (rate(pg_statio_user_indexes_idx_blks_hit_total{%s}[%s]))' % (IDX, RI),
       'sum by (relname, indexrelname) (rate(pg_statio_user_indexes_idx_blks_read_total{%s}[%s]))' % (IDX, RI),
       'sum by (relname, indexrelname) (increase(pg_statio_user_indexes_idx_blks_hit_total{%s}[$__range]))' % IDX,
       'sum by (relname, indexrelname) (increase(pg_statio_user_indexes_idx_blks_read_total{%s}[$__range]))' % IDX],
      0, y, {"relname": "Таблица", "indexrelname": "Индекс", "Value #A": "Из кэша, блоков/с",
             "Value #B": "С диска, блоков/с", "Value #C": "Из кэша за период",
             "Value #D": "С диска за период"},
      w=14, h=8,
      desc="⚠️ Штатных метрик pg_stat_user_indexes (idx_scan, размер индекса) НЕ существует — есть только "
           "блочный ввод-вывод pg_statio_user_indexes. Нулевые «за период» = индекс не читали: это "
           "ближайший доступный признак неиспользуемого индекса, но слабее честного idx_scan == 0 [M33]",
      overrides=[ov("Из кэша за период", [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                          {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                              {"color": "red", "value": None}, {"color": "text", "value": 1}]}}])])
ts("Ввод-вывод индексов /с (топ-10)", [
    ('topk(10, rate(pg_statio_user_indexes_idx_blks_read_total{%s}[%s]))' % (IDX, RI),
     "{{relname}}.{{indexrelname}}: с диска"),
    ('topk(10, rate(pg_statio_user_indexes_idx_blks_hit_total{%s}[%s]))' % (IDX, RI),
     "{{relname}}.{{indexrelname}}: из кэша")],
   14, y, w=10, h=8, desc="Индекс, который постоянно читается с диска, не влезает в shared_buffers")
y += 8

# ======================= 4. ЗАПРОСЫ ========================================
y = row("4. Запросы — pg_stat_statements ($datname)", y)
table("Топ запросов по времени",
      ['sum by (queryid) (topk(15, rate(pg_stat_statements_seconds_total{%s}[%s])))' % (DB, RI),
       'sum by (queryid) (rate(pg_stat_statements_calls_total{%s}[%s]))' % (DB, RI),
       '1000 * sum by (queryid) (rate(pg_stat_statements_seconds_total{%s}[%s])) / clamp_min('
       'sum by (queryid) (rate(pg_stat_statements_calls_total{%s}[%s])), 0.0001)' % (DB, RI, DB, RI),
       'sum by (queryid) (rate(pg_stat_statements_rows_total{%s}[%s]))' % (DB, RI),
       'sum by (queryid) (rate(pg_stat_statements_block_read_seconds_total{%s}[%s]))' % (DB, RI)],
      0, y, {"queryid": "queryid", "Value #A": "Время, с/с", "Value #B": "Вызовов/с",
             "Value #C": "Среднее, мс", "Value #D": "Строк/с", "Value #E": "IO-чтение, с/с"},
      w=14, h=9, byField="queryid",
      desc="⚠️ В штатных метриках НЕТ текста запроса — только queryid (метки datname, user, queryid). "
           "Текст достаётся из БД: SELECT query FROM pg_stat_statements WHERE queryid = <id> [M27 M32]",
      overrides=[ov("Среднее, мс", [{"id": "decimals", "value": 1}])])
ts("Прирост времени по запросам (топ-10)", [
    ('topk(10, rate(pg_stat_statements_seconds_total{%s}[%s]))' % (DB, RI), "{{queryid}}")],
   14, y, w=10, h=9, unit="s",
   desc="Аналог «топ-муверов»: кто именно съедает время сейчас. Сопоставление queryid → текст — см. панель слева [M32]")
y += 9
ts("IO-время запросов /с", [
    ('sum(rate(pg_stat_statements_block_read_seconds_total{%s}[%s]))' % (DB, RI), "чтение"),
    ('sum(rate(pg_stat_statements_block_write_seconds_total{%s}[%s]))' % (DB, RI), "запись")],
   0, y, w=8, unit="s", desc="Требует track_io_timing=on, иначе всегда 0")
ts("Вызовы и строки /с", [
    ('sum(rate(pg_stat_statements_calls_total{%s}[%s]))' % (DB, RI), "вызовов/с (QPS)"),
    ('sum(rate(pg_stat_statements_rows_total{%s}[%s]))' % (DB, RI), "строк/с")],
   8, y, w=8, desc="Сумма вызовов по всем запросам БД — это и есть QPS")
panels.append({"type": "text", "id": nid(), "title": "Ограничения штатных метрик",
    "gridPos": {"h": 7, "w": 8, "x": 16, "y": y},
    "options": {"mode": "markdown", "content": (
        "Дашборд построен **только на штатных метриках** `pg_*` и штатных метках "
        "(`datname`, `schemaname`, `relname`, `indexrelname`, `queryid`). Чего в них нет:\n\n"
        "- **текста запроса** — только `queryid`;\n"
        "- **`pg_stat_user_indexes`** (`idx_scan`, размер индекса) — есть лишь блочный IO "
        "`pg_statio_user_indexes`, поэтому «неиспользуемый индекс» определяется приблизительно;\n"
        "- **bloat таблиц и фрагментации индексов** — нужен отдельный SQL или `pgstattuple`;\n"
        "- **партиций** (родитель, границы) и размеров heap/index/toast по отдельности;\n"
        "- **разделения granted/waiting** в `pg_locks_count`.\n\n"
        "Всё это есть в дашборде «таблицы и сущности (кастомные `pgcol_*`)», который требует "
        "`queries.yaml` на экспортёре.\n\n"
        "**Коллекторы**, без которых часть панелей пуста: `stat_user_tables`, "
        "`statio_user_tables`, `statio_user_indexes`, `stat_statements`, "
        "`long_running_transactions`.")}})
y += 7

dash = {
    "uid": "pg-tables",
    "title": "PostgreSQL — таблицы и сущности",
    "description": "Обслуживание БД на штатных метриках postgres_exporter (pg_*): таблицы, вакуум/анализ, "
                   "индексный IO, запросы. Заголовок каждой панели начинается с [Mnn] — требования из "
                   "таблицы метрик; [доп] — вспомогательная панель.",
    "tags": ["postgresql", "maintenance", "postgres_exporter"],
    "timezone": "browser", "editable": True, "schemaVersion": 39, "version": 1,
    "refresh": "30s", "time": {"from": "now-6h", "to": "now"}, "timepicker": {},
    "graphTooltip": 1, "annotations": {"list": []},
    "templating": {"list": [
        {"name": "ds", "label": "Источник данных", "type": "datasource", "query": "prometheus",
         "regex": "", "refresh": 1, "hide": 0, "multi": False, "includeAll": False,
         "skipUrlSync": False, "options": [],
         "description": "Любой Prometheus-совместимый источник; uid в JSON не прошит",
         "current": {"selected": False, "text": "VictoriaMetrics", "value": "victoriametrics"}},
        {"name": "instance", "label": "Экспортёр", "type": "query", "datasource": DS,
         "definition": "label_values(pg_stat_user_tables_size_bytes, instance)",
         "query": "label_values(pg_stat_user_tables_size_bytes, instance)",
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0,
         "current": {}, "options": []},
        {"name": "datname", "label": "База", "type": "query", "datasource": DS,
         "definition": 'label_values(pg_database_size_bytes{instance="$instance"}, datname)',
         "query": 'label_values(pg_database_size_bytes{instance="$instance"}, datname)',
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0,
         "current": {}, "options": []},
        {"name": "schemaname", "label": "Схема", "type": "query", "datasource": DS,
         "definition": 'label_values(pg_stat_user_tables_size_bytes{instance="$instance", datname="$datname"}, schemaname)',
         "query": 'label_values(pg_stat_user_tables_size_bytes{instance="$instance", datname="$datname"}, schemaname)',
         "refresh": 2, "sort": 1, "multi": True, "includeAll": True, "allValue": ".*", "hide": 0,
         "current": {}, "options": []},
        {"name": "relname", "label": "Таблица", "type": "query", "datasource": DS,
         "definition": 'label_values(pg_stat_user_tables_size_bytes{instance="$instance", datname="$datname", schemaname=~"$schemaname"}, relname)',
         "query": 'label_values(pg_stat_user_tables_size_bytes{instance="$instance", datname="$datname", schemaname=~"$schemaname"}, relname)',
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0,
         "current": {}, "options": []},
    ]},
    "panels": panels,
}

PANEL_IDS = {
    "Размер БД": ["M40"], "Соединений к БД": [], "Cache hit, %": [], "Deadlock'ов за сутки": [],
    "Долгих транзакций": ["M29"], "Возраст старейшей транзакции": ["M29"],
    "Блокировок (всех режимов)": [], "Активных бэкендов": [],
    "TPS с разбивкой по результату": ["M28"], "Rollback ratio, %": ["M28"],
    "Temp-файлы: спиллы на диск": ["M21"], "Сессии по состояниям": [],
    "Блокировки по режимам": [], "Блочный ввод-вывод БД": [],
    "Топ таблиц: размер, вакуум, анализ": ["M36", "M40"],
    "Топ по доле мёртвых строк, %": [], "Изменено с последнего анализа, % строк": ["M36"],
    "Размер таблиц (топ-10)": ["M40"], "Seq scan /с (топ-10)": [],
    "Размер ($relname)": ["M40"], "Строки: живые и мёртвые ($relname)": [],
    "Изменено с анализа против порога autoanalyze ($relname)": ["M36"],
    "С последнего autoanalyze": ["M36"], "С последнего autovacuum": [],
    "Вакуумов всего": [], "Анализов всего": [], "HOT-обновлений, %": [],
    "Cache hit таблицы, %": [], "Tuple-операции /с ($relname)": [],
    "Сканы /с ($relname)": [], "Прочитано строк /с ($relname)": [],
    "Активность индексов": ["M33"], "Ввод-вывод индексов /с (топ-10)": [],
    "Топ запросов по времени": ["M27", "M32"], "Прирост времени по запросам (топ-10)": ["M32"],
    "IO-время запросов /с": [], "Вызовы и строки /с": ["M42"],
}
NO_PREFIX = {"Ограничения штатных метрик"}
missing, row_ids, cur = [], {}, None
for p in panels:
    if p["type"] == "row":
        cur = p; row_ids[id(p)] = []; continue
    t = p["title"]
    if t in NO_PREFIX: continue
    if t not in PANEL_IDS: missing.append(t); continue
    got = PANEL_IDS[t]
    p["title"] = ("[%s] " % " ".join(got) if got else "[доп] ") + t
    if cur is not None: row_ids[id(cur)].extend(got)
if missing:
    raise SystemExit("панели без идентификатора: %r" % missing)
for p in panels:
    if p["type"] == "row":
        got = sorted(set(row_ids[id(p)]))
        if got: p["title"] += "  ·  " + ", ".join(got)

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "grafana", "dashboards", "pg-tables.json")
io.open(out, "w", encoding="utf-8").write(json.dumps(dash, ensure_ascii=False, indent=2))
print("%s: панелей %d, секций %d" % (out, len([p for p in panels if p["type"] != "row"]),
                                     len([p for p in panels if p["type"] == "row"])))
