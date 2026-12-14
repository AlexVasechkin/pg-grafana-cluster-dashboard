#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Генератор grafana/dashboards/pg-users.json — дашборд «PostgreSQL — пользователи»
(требования M46–M51, USER-METRICS.md).

Запуск:  python3 scripts/gen-pg-users.py
Метрики: postgres_exporter/user-queries.yaml (job postgres-users, по экспортёру на узел,
--auto-discover-databases). Фильтр $job выбирает job этих экспортёров.
"""
import io, json, os

DS = {"type": "prometheus", "uid": "${ds}"}
# $job — job экспортёров пользователей: все pgcls_role*/pgcls_schema* и up берутся только из него
CL = 'job="$job", pg_cluster="$pg_cluster"'
# Роли одинаковы на всех узлах: дубли по узлам схлопывает max by (rolname, ...) в каждом запросе
# Фильтры сужают списки по праву доступа (роли — объекты всего экземпляра):
# M46–M48 — только по БД (CONNECT), M51 — по БД и схеме (CONNECT + USAGE)
ACCESS_DB = ' and on(pg_cluster, node, rolname) pgcls_role_db_access{%s, db_name="$db_name"}' % CL
ACCESS = (ACCESS_DB +
          ' and on(pg_cluster, node, rolname) pgcls_role_schema_access{%s, db_name="$db_name", schema="$schema"}'
          % CL)
NOT_SELECTED = "(не выбран)"
DAY = 86400

panels, _id = [], [0]
def nid():
    _id[0] += 1
    return _id[0]

def target(expr, ref):
    return {"datasource": DS, "expr": expr, "refId": ref, "format": "table", "instant": True}

def row(title, y):
    panels.append({"type": "row", "id": nid(), "title": title, "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})

def ov(name, *props):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k, "value": v} for k, v in props]}

YES_NO = ("mappings", [{"type": "value", "options": {
    "true": {"text": "да", "index": 0}, "false": {"text": "нет", "index": 1}}}])
SUPER = ("mappings", [{"type": "value", "options": {
    "true": {"text": "да", "color": "red", "index": 0},
    "false": {"text": "нет", "color": "text", "index": 1}}}])
# 0 = бессрочно: подставляется запросом, чтобы колонка не пропадала, когда сроков нет ни у кого
FOREVER = ("mappings", [{"type": "value", "options": {"0": {"text": "бессрочно", "index": 0}}}])
COLOR_TEXT = ("custom.cellOptions", {"type": "color-text"})
COLOR_BG = ("custom.cellOptions", {"type": "color-background"})
DATE = ("unit", "time:YYYY-MM-DD HH:mm")
def width(px):
    return ("custom.width", px)
def fixed(color):
    return ("color", {"mode": "fixed", "fixedColor": color})
def steps(*pairs):
    return ("thresholds", {"mode": "absolute",
                           "steps": [{"color": c, "value": v} for c, v in pairs]})

def table(title, desc, grid, targets, rename, order, overrides, sort, no_value):
    """rename: поле → заголовок; order: заголовки слева направо; прочие поля скрываются."""
    panels.append({
        "type": "table", "id": nid(), "title": title, "datasource": DS, "description": desc,
        "gridPos": grid, "targets": targets,
        "transformations": (
            [{"id": "joinByField", "options": {"byField": "rolname", "mode": "outer"}}]
            if len(targets) > 1 else []) + [
            {"id": "organize", "options": {
                "renameByName": rename,
                "excludeByName": {},
                "indexByName": {f: order.index(rename[f]) for f in rename}}},
            # всё, что не переименовано (Time N, Value #X без заголовка), — служебные поля
            {"id": "filterFieldsByName", "options": {"include": {"names": order}}}],
        "fieldConfig": {
            "defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}},
                         "noValue": no_value},
            "overrides": overrides},
        "options": {"showHeader": True, "cellHeight": "sm", "sortBy": sort,
                    "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""}},
    })

# --- Баннер: идёт ли сбор ---------------------------------------------------
panels.append({
    "type": "stat", "id": nid(), "title": "Сбор данных о ролях $pg_cluster (job $job)",
    "datasource": DS,
    "description": "1 = хотя бы один экспортёр пользователей (job $job) кластера отвечает. 0 = "
                   "все экспортёры недоступны: пустые таблицы ниже тогда НЕ означают «всё хорошо».",
    "gridPos": {"h": 3, "w": 24, "x": 0, "y": 0},
    "targets": [{"datasource": DS, "refId": "A", "instant": True,
                 "expr": 'max(up{%s}) or vector(0)' % CL}],
    "fieldConfig": {"defaults": {
        "mappings": [{"type": "value", "options": {
            "0": {"text": "НЕТ ДАННЫХ — пустые таблицы ниже не означают «всё хорошо»",
                  "color": "red", "index": 0},
            "1": {"text": "Сбор работает", "color": "green", "index": 1}}}],
        "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                     {"color": "green", "value": 1}]}},
        "overrides": []},
    "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                "colorMode": "background", "graphMode": "none", "textMode": "value",
                "justifyMode": "center"},
})

# --- 1. VALID UNTIL --------------------------------------------------------
row("1. Срок действия пароля (VALID UNTIL) — БД $db_name  ·  M46, M47, M48", 3)

VU = "pgcls_role_valid_until_seconds{%s}" % CL
def valid_until_targets(cond, delta):
    """A — VALID UNTIL (мс) + LOGIN/Superuser; B — осталось/просрочено, с."""
    a = ("max by (rolname, rolcanlogin, rolsuper) (1000 * %s * on(pg_cluster, node, rolname) "
         "group_left(rolcanlogin, rolsuper) pgcls_role_info{%s} and on(pg_cluster, node, rolname) (%s)%s)"
         % (VU, CL, cond, ACCESS_DB))
    b = "max by (rolname) ((%s)%s)" % (delta, ACCESS_DB)
    return [target(a, "A"), target(b, "B")]

def vu_table(mid, title, desc, x, cond, delta, delta_name, delta_color, sort_desc):
    table("[%s] %s" % (mid, title), desc, {"h": 9, "w": 8, "x": x, "y": 4},
          valid_until_targets(cond, delta),
          {"rolname": "Пользователь", "Value #A": "VALID UNTIL", "Value #B": delta_name,
           "rolcanlogin": "LOGIN", "rolsuper": "Superuser"},
          ["Пользователь", "VALID UNTIL", delta_name, "LOGIN", "Superuser"],
          # треть ширины: фиксируем узкие колонки, остаток отдаём имени пользователя
          [ov("Пользователь", ("custom.minWidth", 90)),
           ov("VALID UNTIL", DATE, width(130)),
           ov(delta_name, ("unit", "dtdurations"), delta_color, COLOR_BG, width(110)),
           ov("LOGIN", YES_NO, width(62)), ov("Superuser", SUPER, COLOR_TEXT, width(90))],
          [{"displayName": "VALID UNTIL", "desc": sort_desc}], "Нет таких пользователей")

vu_table("M46", "Срок действия истёк",
         "Роли, у которых `rolvaliduntil` уже в прошлом: вход по паролю для них отклоняется. "
         "Недавно истёкшие — сверху. Бессрочные роли (NULL / infinity) сюда не попадают. "
         "Список сужен фильтром БД: только роли с CONNECT на $db_name. Фильтр схемы не влияет.",
         0, "%s < time()" % VU, "time() - %s > 0" % VU, "Просрочено", fixed("red"), True)
vu_table("M47", "Истекает менее чем через 3 суток",
         "Осталось от 0 до 72 ч (`VALID UNTIL − time()`). Ближайшие — сверху. "
         "Список сужен фильтром БД (CONNECT на $db_name), фильтр схемы не влияет.",
         8, "%s - time() >= 0 < %d" % (VU, 3 * DAY), "%s - time() >= 0 < %d" % (VU, 3 * DAY),
         "Осталось", fixed("orange"), False)
vu_table("M48", "Истекает менее чем через 7 дней",
         "Осталось от 0 до 7 суток, строки M47 включены и подсвечены оранжевым (< 72 ч), "
         "остальные — жёлтым. Список сужен фильтром БД (CONNECT на $db_name), фильтр схемы не влияет.",
         16, "%s - time() >= 0 < %d" % (VU, 7 * DAY), "%s - time() >= 0 < %d" % (VU, 7 * DAY),
         "Осталось", steps(("orange", None), ("yellow", 3 * DAY)), False)

# --- 2. Членство -----------------------------------------------------------
row("2. Членство пользователя $rolname в ролях  ·  M49", 13)
table("[M49] Роли пользователя $rolname",
      "Роли, в которые входит пользователь из фильтра «Пользователь»: прямо или через другие роли "
      "(рекурсивно по `pg_auth_members`). «Уровень» 1 = прямое членство. INHERIT = права роли "
      "наследуются по всей цепочке; ADMIN OPTION — на последнем звене. Встроенные роли pg_* "
      "(pg_read_all_data и т. п.) показываются. Фильтры БД и схемы на эту панель не влияют.",
      {"h": 8, "w": 24, "x": 0, "y": 14},
      [target("max by (role, membership, inherit, admin, role_super) "
              '(pgcls_role_membership_depth{%s, rolname="$rolname"})' % CL, "A")],
      {"role": "Роль", "membership": "Членство", "Value": "Уровень", "inherit": "INHERIT",
       "admin": "ADMIN OPTION", "role_super": "Superuser у роли"},
      ["Роль", "Членство", "Уровень", "INHERIT", "ADMIN OPTION", "Superuser у роли"],
      [ov("INHERIT", YES_NO), ov("ADMIN OPTION", YES_NO),
       ov("Superuser у роли", SUPER, COLOR_TEXT)],
      [{"displayName": "Уровень", "desc": False}],
      "Выберите пользователя в фильтре «Пользователь» (или он не входит ни в одну роль)")

# --- 3. Superuser и NOLOGIN ------------------------------------------------
row("3. Привилегированные и неактивные роли  ·  M50, M51", 22)
table("[M50] Superuser",
      "Все роли с `rolsuper = true` на кластере $pg_cluster. Фильтрами БД и схемы не сужается: "
      "у superuser доступ есть везде. Пустой VALID UNTIL = бессрочно.",
      {"h": 9, "w": 12, "x": 0, "y": 23},
      [target('max by (rolname, rolcanlogin) (pgcls_role_info{%s, rolsuper="true"})' % CL, "A"),
       target('max by (rolname) (((1000 * %s and on(pg_cluster, node, rolname) %s) '
              'or on(pg_cluster, node, rolname) (0 * %s)))'
              % (VU, 'pgcls_role_info{%s, rolsuper="true"}' % CL,
                 'pgcls_role_info{%s, rolsuper="true"}' % CL), "B")],
      {"rolname": "Роль", "rolcanlogin": "LOGIN", "Value #B": "VALID UNTIL"},
      ["Роль", "LOGIN", "VALID UNTIL"],
      [ov("LOGIN", YES_NO), ov("VALID UNTIL", DATE, FOREVER)],
      [{"displayName": "Роль", "desc": False}], "Нет ролей superuser")
table("[M51] NOLOGIN",
      "Роли с `rolcanlogin = false` — обычно групповые роли. «Членов» = прямых участников роли; "
      "0 (серым) = роль-сирота, кандидат на удаление. Встроенные роли pg_* исключены. "
      "Список сужен фильтрами БД и схемы по праву доступа.",
      {"h": 9, "w": 12, "x": 12, "y": 23},
      [target("max by (rolname, rolsuper) (pgcls_role_members_count{%s} * on(pg_cluster, node, rolname) "
              'group_left(rolsuper) pgcls_role_info{%s, rolcanlogin="false"}%s)' % (CL, CL, ACCESS), "A")],
      {"rolname": "Роль", "Value": "Членов в роли", "rolsuper": "Superuser"},
      ["Роль", "Членов в роли", "Superuser"],
      [ov("Членов в роли", steps(("#808080", None), ("text", 1)), COLOR_TEXT),
       ov("Superuser", SUPER, COLOR_TEXT)],
      [{"displayName": "Роль", "desc": False}], "Нет ролей NOLOGIN")

def var(name, label, query, current=None, regex=""):
    return {"name": name, "label": label, "type": "query", "datasource": DS,
            "definition": query, "query": query, "regex": regex, "refresh": 2, "sort": 1,
            "multi": False, "includeAll": False, "hide": 0,
            "current": current or {}, "options": []}

def cur(v):
    return {"selected": False, "text": v, "value": v}

dashboard = {
    "uid": "pg-users",
    "title": "PostgreSQL — пользователи",
    "description": "Срок действия паролей (VALID UNTIL), членство в ролях, superuser и NOLOGIN. "
                   "Требования M46–M51 — USER-METRICS.md, метрики — postgres_exporter/user-queries.yaml.",
    "tags": ["postgresql", "users", "security"],
    "timezone": "browser", "editable": True, "schemaVersion": 39, "version": 1,
    "refresh": "5m", "time": {"from": "now-1h", "to": "now"}, "timepicker": {},
    "graphTooltip": 0,
    "links": [{"title": "Другие дашборды PostgreSQL", "type": "dashboards", "tags": ["postgresql"],
               "asDropdown": False, "icon": "external link", "includeVars": True, "keepTime": True,
               "targetBlank": False, "tooltip": "", "url": ""}],
    "templating": {"list": [
        {"name": "ds", "label": "Источник данных", "type": "datasource", "query": "prometheus",
         "regex": "", "refresh": 1, "hide": 0, "multi": False, "includeAll": False,
         "skipUrlSync": False,
         "description": "Любой Prometheus-совместимый источник. Все панели и переменные ходят через ${ds}, uid нигде не прошит.",
         "current": {"selected": False, "text": "VictoriaMetrics", "value": "victoriametrics"},
         "options": []},
        # job, в котором собраны метрики пользователей; от него зависят все фильтры ниже
        var("job", "Job", "label_values(pgcls_role_info, job)", cur("postgres-users")),
        var("pg_cluster", "Кластер / сервер", 'label_values(up{job="$job"}, pg_cluster)'),
        var("db_name", "База", "label_values(pgcls_role_db_access{%s}, db_name)" % CL, cur("postgres")),
        var("schema", "Схема",
            'label_values(pgcls_schema_info{%s, db_name="$db_name"}, schema)' % CL, cur("public")),
        # query_result, чтобы добавить пустое значение: «(» сортируется раньше букв
        var("rolname", "Пользователь",
            'query_result(max by (rolname) (pgcls_role_info{%s, rolcanlogin="true"}) '
            'or label_replace(vector(0), "rolname", "%s", "", ""))' % (CL, NOT_SELECTED),
            cur(NOT_SELECTED), regex='/rolname="([^"]+)"/'),
    ]},
    "panels": panels,
}

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "grafana", "dashboards", "pg-users.json")
with io.open(out, "w", encoding="utf-8") as f:
    json.dump(dashboard, f, ensure_ascii=False, indent=2)
    f.write("\n")
print("written", os.path.normpath(out), "panels:", len(panels))
