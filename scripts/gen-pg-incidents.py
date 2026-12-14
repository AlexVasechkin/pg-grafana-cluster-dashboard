#!/usr/bin/env python3
"""Generate the provisioned PostgreSQL incident dashboard from its PromQL checks."""

import argparse
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DS = {"type": "prometheus", "uid": "${ds}"}
CLUSTER = 'pg_cluster="$pg_cluster"'
SELECTED_NODE = 'node="$node"'
NODE = "pg_cluster,node"
GROUP = "pg_cluster"
SLOT = f"{NODE},slot_name,slot_type"
DB = f"{NODE},db_name"
ETCD = "pg_cluster,etcd_node"
RECEIVER = f"{NODE},application_name,client_addr"
FILESYSTEM = f"{NODE},mountpoint"
MiB = 1024**2

CRITICAL = ("1", "Критично")
WARNING = ("2", "Предупреждение")
UNKNOWN = ("3", "Нет данных")
EVENT = ("4", "Событие")
CONFIG = ("5", "Требуется настройка")
OK = ("6", "В норме")
NA = ("7", "Не применимо")
EMPTY = ("8", "Активных инцидентов нет")


def quoted(text):
    return json.dumps(text, ensure_ascii=False)


def selector(metric, labels=""):
    return f'{metric}{{{CLUSTER}{"," + labels if labels else ""}}}'


def fresh(series):
    return f"({series} and (time() - timestamp({series}) < 60))"


def aggregate(series, keys, op="max"):
    return f"{op} by ({keys}) ({series})"


def match(left, op, right, keys):
    return f"(({left}) {op} on({keys}) ({right}))"


def sustained(condition, seconds):
    # A true sample contributes 1, a false sample cancels the entire window.
    # The required sum also rules out missing evaluations.
    points = seconds // 15
    window = f"(({condition}) * {points + 2} - {points + 1})[{seconds}s:15s]"
    return f"(sum_over_time({window}) >= {points})"


def increase(series):
    window = f"{series}[15m]"
    observed = f"(count_over_time({series}[60s]) > bool 0)"
    return match(f"increase({window}) and count_over_time({window}) >= 2", "and",
                 sustained(observed, 840), '__name__,instance,job,pg_cluster,node,db_name')


class Dashboard:
    def __init__(self):
        self.targets = []

    def row(self, query, status, title, *, keys=GROUP, objects=(), threshold="—", window="—", panel=16, unit=None):
        rank, label = status
        # All rows have the same visible columns. The link can use additional labels.
        expr = aggregate(query, keys)
        if "node" in keys.split(","):
            # Apply the display scope after any cluster-wide role or quorum calculation.
            expr = match(expr, "and", 'label_replace(vector(1), "node", "$node", "", "")', "node")
        # Grafana returns one numeric Value column per query. Put the formatted
        # observation in a common label before merging the frames.
        if unit and status != UNKNOWN:
            expr = f'count_values by ({keys}) ("observation", round({expr}, 0.1))'
            if isinstance(unit, tuple):
                for number, caption in enumerate(unit):
                    expr = f'label_replace({expr}, "reading", {quoted(caption)}, "observation", "^{number}$")'
            else:
                expr = f'label_replace({expr}, "reading", {quoted("$1 " + unit)}, "observation", "(.+)")'
        else:
            expr = f'label_replace({expr}, "reading", "—", "", ".*")'
        expr = f'label_join({expr}, "object", " / ", {", ".join(map(quoted, objects))})' if objects else expr
        labels = {"status": label, "check": title, "threshold": threshold, "window": window,
                  "sort_key": f"{rank} {title}", "detail": str(panel)}
        if not objects:
            labels["object"] = "Кластер"
        for name, value in labels.items():
            expr = f'label_replace({expr}, "{name}", {quoted(value)}, "", ".*")'
        return expr

    def target(self, expressions):
        # Keep each query comfortably below VictoriaMetrics' default query length limit.
        batches = []
        batch = []
        for expression in expressions:
            if batch and sum(len(item.encode()) + 4 for item in batch) + len(expression.encode()) > 12000:
                batches.append(batch)
                batch = []
            batch.append(expression)
        if batch:
            batches.append(batch)
        for batch in batches:
            self.targets.append({"refId": f"I{len(self.targets) + 1}", "datasource": DS,
                                 "expr": "\nor ".join(batch), "instant": True, "range": False,
                                 "format": "table", "editorMode": "code"})

    def check(self, title, value, levels, *, unit, keys=GROUP, objects=(), panel=16, expected=None,
              display=1, normal_window="—", expectation="—", available=None):
        out = []
        higher = []
        options = dict(keys=keys, objects=objects, panel=panel, unit=unit)
        for status, condition, threshold, window in levels:
            result = match(value, "and", condition, keys)
            if higher:
                result = match(result, "unless", " or ".join(higher), keys)
            out.append(self.row(f"({result}) / {display}", status, title,
                                threshold=threshold, window=window, **options))
            higher.append(condition)
        if expected is not None:
            missing = match(expected, "unless", available or value, keys)
            out.append(self.row(f"0 * ({missing}) - 1", UNKNOWN, title, **options))
        normal = match(value, "unless", " or ".join(higher), keys)
        normal = f"({normal}) and on() (vector(${{show_all:raw}}) == 1)"
        out.append(self.row(f"({normal}) / {display}", OK, title, threshold=expectation,
                            window=normal_window, **options))
        self.target(out)

    def message(self, query, status, title, **options):
        expr = self.row(query, status, title, **options)
        self.target([expr])


def build_checks(dashboard, profiles):
    up_raw = selector("up", 'job="$job"')
    up = aggregate(fresh(up_raw), NODE)
    expected = aggregate(f"present_over_time({up_raw}[1h])", NODE)
    target_cluster = aggregate(expected, GROUP)
    # Use the scrape inventory to retain nodes with up=0 and recently missing targets.
    ha_up = selector("up", 'job="$job",ha="patroni"')
    ha = aggregate(f"present_over_time({ha_up}[1h])", GROUP)
    standalone = match(target_cluster, "unless", ha, GROUP)
    online = f"({up} == 1)"
    pg_up = aggregate(fresh(selector("pg_up", 'job="$job"')), NODE)
    pg_up = match(pg_up, "and", online, NODE)
    connected = f"({pg_up} == 1)"
    sql_role = match(aggregate(fresh(selector("pgcls_node_is_primary", 'job="$job"')), NODE),
                     "and", connected, NODE)
    primary_nodes = f"({sql_role} == 1)"
    primary_count = aggregate(sql_role, GROUP, "sum")
    expected_total = aggregate(expected, GROUP, "count")
    all_roles = match(aggregate(sql_role, GROUP, "count"), "==", expected_total, GROUP)
    single_primary = match(primary_nodes, "and", f"({primary_count} == 1)", GROUP)
    ha_primary = match(single_primary, "and", ha, GROUP)

    def sql(metric, keys=NODE, labels=""):
        filters = 'job="$job"' + (f",{labels}" if labels else "")
        return match(aggregate(fresh(selector(metric, filters)), keys), "and", connected, NODE)

    def node_metric(metric, keys=NODE):
        return aggregate(fresh(selector(metric, 'job="node"')), keys)

    def for_each(value, comparison, seconds):
        return sustained(f"({value}) {comparison}", seconds)

    down = for_each(up, "== bool 0", 60)
    dashboard.check("Экспортёр PostgreSQL недоступен", up, [
        (CRITICAL, match(down, "and", standalone, GROUP), "up = 0", "60 с"),
        (WARNING, down, "up = 0", "60 с"),
    ], unit=("Недоступен", "Доступен"), keys=NODE, objects=("node",), expected=expected)

    patroni_up_raw = selector("up", 'job="patroni"')
    patroni_up = aggregate(fresh(patroni_up_raw), NODE)
    patroni_expected = aggregate(f"present_over_time({patroni_up_raw}[1h])", NODE)
    patroni_online = f"({patroni_up} == 1)"

    def patroni(metric):
        series = aggregate(fresh(selector(metric, 'job="patroni"')), NODE)
        return match(match(series, "and", patroni_online, NODE), "and", ha, GROUP)

    patroni_primary = patroni("patroni_primary")
    unavailable = for_each(pg_up, "== bool 0", 60)
    primary_unavailable = match(unavailable, "and", f"({patroni_primary} == 1)", NODE)
    standalone_unavailable = match(unavailable, "and", standalone, GROUP)
    dashboard.check("[M04] PostgreSQL недоступен", pg_up, [
        (CRITICAL, f"{standalone_unavailable} or {primary_unavailable}", "pg_up = 0", "60 с"),
        (WARNING, unavailable, "pg_up = 0", "60 с"),
    ], unit=("Нет подключения", "Есть подключение"), keys=NODE, objects=("node",), expected=online)

    multiple = for_each(primary_count, ">= bool 2", 30)
    trusted_roles = match(primary_count, "and", all_roles, GROUP)
    no_primary = for_each(trusted_roles, "== bool 0", 60)
    leader_visibility = f"({primary_count} > 0) or {trusted_roles}"
    dashboard.check("[M01] Число SQL-primary", primary_count, [
        (CRITICAL, multiple, "≥ 2 primary", "2 сбора"),
        (CRITICAL, no_primary, "0 primary", "60 с"),
    ], unit="primary", panel=17, expected=target_cluster, available=leader_visibility, expectation="1 primary")

    running = patroni("patroni_postgres_running")
    patroni_state = match(patroni_primary, "*", running, NODE)
    running_primary = aggregate(patroni_state, GROUP, "sum")
    all_patroni = match(aggregate(patroni_state, GROUP, "count"), "==", expected_total, GROUP)
    trusted_patroni = match(running_primary, "and", all_patroni, GROUP)
    dashboard.check("[M04] Работающий primary по Patroni", running_primary, [
        (CRITICAL, for_each(trusted_patroni, "== bool 0", 60), "0 primary", "60 с"),
    ], unit="primary", panel=26, expected=ha, available=f"({running_primary} > 0) or {trusted_patroni}", expectation="1 primary")
    dashboard.check("Сбор Patroni", patroni_up, [
        (WARNING, for_each(patroni_up, "== bool 0", 60), "up = 0", "60 с"),
    ], unit=("Недоступен", "Доступен"), keys=NODE, objects=("node",), panel=26, expected=patroni_expected)

    etcd_up_raw = selector("up", 'job="etcd"')
    etcd_members = aggregate(f"present_over_time({etcd_up_raw}[1h])", ETCD)
    etcd_count = aggregate(etcd_members, GROUP, "count")
    etcd_up = aggregate(fresh(etcd_up_raw), ETCD)
    etcd_online = f"({etcd_up} == 1)"
    etcd_online_count = aggregate(etcd_up, GROUP, "sum")
    etcd_online_count = f"({etcd_online_count} or (0 * {etcd_count}))"
    etcd_leader = match(aggregate(fresh(selector("etcd_server_has_leader", 'job="etcd"')), ETCD),
                        "and", etcd_online, ETCD)
    leaders_reported = aggregate(etcd_leader, GROUP, "sum")
    quorum = match(etcd_online_count, ">=", f"floor({etcd_count} / 2) + 1", GROUP)
    coverage = match(aggregate(etcd_leader, GROUP, "count"), "==", etcd_online_count, GROUP)
    trusted_etcd = match(quorum, "and", coverage, GROUP)
    verified_leaders = match(leaders_reported, "and", trusted_etcd, GROUP)
    dashboard.check("[M03] Лидер etcd", verified_leaders, [
        (CRITICAL, for_each(verified_leaders, "== bool 0", 120), "0 членов видят лидера", "2 мин"),
    ], unit="узл. с лидером", panel=23, expected=ha, expectation="Лидер виден большинству")
    member_signal = match(etcd_leader, "and", f"({verified_leaders} > 0)", GROUP)
    dashboard.check("[M03] Член etcd не видит лидера", member_signal, [
        (WARNING, for_each(member_signal, "== bool 0", 120), "Нет лидера у члена", "2 мин"),
    ], unit=("Лидер недоступен", "Лидер виден"), keys=ETCD, objects=("etcd_node",), panel=28)

    timeline_raw = selector("patroni_postgres_timeline", 'job="patroni"')
    timeline_events = aggregate(f"changes({timeline_raw}[15m])", GROUP)
    dashboard.check("[M02] Изменение timeline", timeline_events, [
        (EVENT, f"({timeline_events} > 0)", "≥ 1 изменение", "15 мин"),
    ], unit="изм. за 15 мин", panel=27, expected=ha, available=aggregate(patroni("patroni_postgres_timeline"), GROUP))

    lag = match(sql("pgcls_repl_replay_lag_bytes", RECEIVER, 'sync_state="async"'), "and", ha_primary, NODE)
    dashboard.check("[M07] Отставание асинхронного получателя WAL", lag, [
        (CRITICAL, for_each(lag, f">= bool {256 * MiB}", 300), "≥ 256 МиБ", "5 мин"),
        (WARNING, for_each(lag, f">= bool {64 * MiB}", 300), "≥ 64 МиБ", "5 мин"),
    ], unit="МиБ", keys=RECEIVER, objects=("node", "application_name", "client_addr"), panel=38, display=MiB)

    retained = sql("pgcls_slot_retained_bytes", SLOT)
    active = sql("pgcls_slot_active", SLOT)
    slot_status = sql("pgcls_slot_wal_status_code", SLOT)
    inactive_retained = match(f"({retained} >= bool {1024 * MiB})", "and", f"({active} == 0)", SLOT)
    dashboard.check("[M09 M10] Слот удерживает WAL или потерян", retained, [
        (CRITICAL, f"({slot_status} == 3)", "Слот lost · значение в МиБ", "Сейчас"),
        (WARNING, sustained(inactive_retained, 600), "Неактивен и ≥ 1 024 МиБ", "10 мин"),
    ], unit="МиБ", keys=SLOT, objects=("node", "slot_name"), panel=45, display=MiB,
        expected=f"{active} or {slot_status}")

    connections = sql("pgcls_sess_conn_used_pct")
    dashboard.check("[M24] Слоты подключений на исходе", connections, [
        (CRITICAL, for_each(connections, ">= bool 95", 120), "≥ 95 %", "2 мин"),
        (WARNING, for_each(connections, ">= bool 80", 300), "≥ 80 %", "5 мин"),
    ], unit="%", keys=NODE, objects=("node",), panel=62, expected=connected)

    locks = sql("pgcls_sess_locks_not_granted")
    dashboard.check("[M26] Очередь блокировок", locks, [
        (CRITICAL, for_each(locks, ">= bool 10", 300), "≥ 10 блокировок", "5 мин"),
        (WARNING, for_each(locks, ">= bool 1", 120), "≥ 1 блокировки", "2 мин"),
    ], unit="блок.", keys=NODE, objects=("node",), panel=55, expected=connected)

    xid = sql("pgcls_db_xid_pct", DB)
    db_size = sql("pgcls_db_size_bytes", DB)
    dashboard.check("[M19] Возраст XID", xid, [
        (WARNING, for_each(xid, ">= bool 95", 600), "≥ 95 % от freeze_max_age", "10 мин"),
    ], unit="% порога заморозки", keys=DB, objects=("node", "db_name"), panel=52, expected=db_size)
    dashboard.message(f"0 * {match(connected, 'unless', db_size, NODE)} - 1", UNKNOWN,
                      "Нет метрик баз PostgreSQL", keys=NODE, objects=("node",), panel=86)

    checksum_flag = sql("pgcls_setting_flag", NODE, 'name="data_checksums"')
    checksum_enabled = f"({checksum_flag} == 1)"
    checksum_increment = aggregate(increase(selector("pgcls_db_checksum_failures", 'job="$job"')), DB)
    checksum_increment = match(checksum_increment, "and", checksum_enabled, NODE)
    dashboard.check("[M38] Ошибки контрольных сумм", checksum_increment, [
        (CRITICAL, f"({checksum_increment} > 0)", "> 0 ошибок", "15 мин"),
    ], unit="ош. за 15 мин", keys=DB, objects=("node", "db_name"), panel=56,
        expected=match(db_size, "and", checksum_enabled, NODE))
    dashboard.message(f"0 * {match(connected, 'unless', checksum_flag, NODE)} - 1", UNKNOWN,
                      "Неизвестен режим контрольных сумм", keys=NODE, objects=("node",), panel=74)
    dashboard.message(f"(0 * ({checksum_flag} == 0) - 1) and on() (vector(${{show_all:raw}}) == 1)", NA,
                      "[M38] Контрольные суммы выключены", keys=NODE, objects=("node",), panel=74)

    oom = aggregate(increase(selector("node_vmstat_oom_kill", f'job="node",{SELECTED_NODE}')), NODE)
    dashboard.check("[M41] OOM-kill на хосте", oom, [
        (CRITICAL, f"({oom} > 0)", "> 0 OOM-kill", "15 мин"),
    ], unit="OOM за 15 мин", keys=NODE, objects=("node",), panel=11, expected=expected)
    dashboard.message(f"(0 * ({standalone}) - 1) and on() (vector(${{show_all:raw}}) == 1)", NA,
                      "[M03 M05–M08] HA-проверки")

    add_profile_checks(dashboard, profiles, ha, ha_primary, expected, target_cluster, sql, node_metric, for_each)
    dashboard.message(f'absent({up_raw}) unless on() {target_cluster}', UNKNOWN,
                      "Нет целей сбора PostgreSQL", panel=19)
    node_up = selector("up", f'job="$job",{SELECTED_NODE}')
    dashboard.message(match(f"absent_over_time({node_up}[1h])", "and", target_cluster, GROUP),
                      UNKNOWN, "Нет цели сбора для выбранного узла", keys=NODE, objects=("node",), panel=19)
    dashboard.message(f"0 * {target_cluster} - 1", EMPTY, "Все доступные проверки", panel=19)


def add_profile_checks(dashboard, profiles, ha, primary, nodes, clusters, sql, node_metric, for_each):
    def configured(scope, clusters_with_rule):
        names = "|".join(re.escape(name) for name in clusters_with_rule)
        if not names:
            return f"({scope}) and on() (vector(0) == 1)"
        mask = aggregate(f'present_over_time(up{{job="$job",pg_cluster=~{quoted(names)}}}[1h])', GROUP)
        return match(scope, "and", mask, GROUP)

    def entries(rule):
        return {name: rules[rule] for name, rules in profiles.items() if rule in rules}

    def scope_for(cluster, scope):
        return configured(scope, [cluster])

    rules = {"standbys": ("[M08] Число получателей WAL", ha, 42),
             "synchronous": ("[M05 M06] Синхронная репликация", ha, 40),
             "archiving": ("[M12 M13] Профиль архивации", clusters, 48),
             "filesystems": ("[M37] Точки монтирования PGDATA и WAL", clusters, 46)}
    for key, (title, scope, panel) in rules.items():
        if not entries(key):
            missing = scope
        else:
            missing = match(scope, "unless", configured(scope, entries(key)), GROUP)
        dashboard.message(f"0 * ({missing}) - 1", CONFIG, title, panel=panel)

    for cluster, count in entries("standbys").items():
        leader = scope_for(cluster, primary)
        value = match(sql("pgcls_node_standby_count"), "and", leader, NODE)
        dashboard.check("[M08] Потеря получателей WAL", value, [
            (CRITICAL, for_each(value, "== bool 0", 120) if count else "vector(0) == 1", "0 получателей", "2 мин"),
            (WARNING, for_each(value, f"< bool {count}", 120), f"< {count} получателей", "2 мин"),
        ], unit="получ.", keys=NODE, objects=("node",), panel=42, expected=leader, expectation=f"≥ {count} получателей")

    for cluster, profile in entries("synchronous").items():
        count, mode = profile["minimum"], profile["mode"]
        leader = scope_for(cluster, primary)
        labels = f'sync_state={quoted(mode)}'
        lag = match(sql("pgcls_repl_flush_lag_seconds", RECEIVER, labels), "and", leader, NODE)
        if mode == "sync":
            value = match(sql("pgcls_node_sync_standby_count"), "and", leader, NODE)
        else:
            total = aggregate(fresh(selector("pgcls_node_standby_count", 'job="$job"')), NODE)
            senders = aggregate(fresh(selector("pgcls_repl_state_streaming", 'job="$job"')), RECEIVER)
            quorum_series = aggregate(fresh(selector("pgcls_repl_flush_lag_seconds",
                                                    'job="$job",sync_state="quorum"')), RECEIVER)
            senders_count = f"({aggregate(senders, NODE, 'count')} or (0 * {total}))"
            senders_complete = match(senders_count, "==", total, NODE)
            quorum_count = f"({aggregate(quorum_series, NODE, 'count')} or (0 * {total}))"
            value = match(quorum_count, "and", senders_complete, NODE)
            value = match(value, "and", leader, NODE)
        dashboard.check("[M05] Потеря синхронных получателей WAL", value, [
            (CRITICAL, for_each(value, f"< bool {count}", 120), f"< {count} получателей ({mode})", "2 мин"),
        ], unit="синхр. получ.", keys=NODE, objects=("node",), panel=42, expected=leader, expectation=f"≥ {count} получателей")
        dashboard.check("[M06] Задержка подтверждения WAL", lag, [
            (WARNING, for_each(lag, ">= bool 1", 300), "≥ 1 с", "5 мин"),
        ], unit="с", keys=RECEIVER, objects=("node", "application_name", "client_addr"), panel=40)

    for cluster, names in entries("archiving").items():
        for name in names:
            selected = aggregate(f'present_over_time(up{{job="$job",pg_cluster={quoted(cluster)},node={quoted(name)}}}[1h])', NODE)
            desired = match(nodes, "and", selected, NODE)
            mode = match(sql("pgcls_archiver_mode_on"), "and", desired, NODE)
            dashboard.check("[M12] Обязательная архивация отключена", mode, [
                (CRITICAL, for_each(mode, "== bool 0", 120), "archive_mode выключен", "2 мин"),
            ], unit=("Выключена", "Включена"), keys=NODE, objects=("node",), panel=48, expected=desired, expectation="Архивация включена")
            enabled = f"({mode} == 1)"
            failures = aggregate(increase(selector("pgcls_archiver_failed_count", 'job="$job"')), NODE)
            failures = match(failures, "and", enabled, NODE)
            dashboard.check("[M12] Ошибки архивации", failures, [
                (WARNING, f"({failures} > 0)", "> 0 ошибок", "15 мин"),
            ], unit="ош. за 15 мин", keys=NODE, objects=("node",), panel=48, expected=enabled)
            queue = match(sql("pgcls_archiver_ready_count"), "and", enabled, NODE)
            dashboard.check("[M13] Очередь архивации", queue, [
                (CRITICAL, for_each(queue, ">= bool 64", 300), "≥ 64 сегментов", "5 мин"),
                (WARNING, for_each(queue, ">= bool 16", 300), "≥ 16 сегментов", "5 мин"),
            ], unit="сегм.", keys=NODE, objects=("node",), panel=48, expected=enabled)
        if not names:
            disabled = scope_for(cluster, clusters)
            dashboard.message(f"(0 * {disabled} - 1) and on() (vector(${{show_all:raw}}) == 1)", NA,
                              "[M12 M13] Архивация не предусмотрена профилем", panel=48)

    for cluster, mountpoints in entries("filesystems").items():
        for name, points in mountpoints.items():
            selected = aggregate(f'present_over_time(up{{job="$job",pg_cluster={quoted(cluster)},node={quoted(name)}}}[1h])', NODE)
            desired_node = match(nodes, "and", selected, NODE)
            for path in dict.fromkeys(points):
                desired = f'label_replace({desired_node}, "mountpoint", {quoted(path)}, "", ".*")'
                size = match(node_metric("node_filesystem_size_bytes", FILESYSTEM), "and", desired, FILESYSTEM)
                avail = match(node_metric("node_filesystem_avail_bytes", FILESYSTEM), "and", desired, FILESYSTEM)
                percentage = f"(100 * (1 - {match(avail, '/', f'({size} > 0)', FILESYSTEM)}))"
                dashboard.check("[M37] Заполнение файловой системы", percentage, [
                    (CRITICAL, for_each(percentage, ">= bool 95", 300), "≥ 95 %", "5 мин"),
                    (WARNING, for_each(percentage, ">= bool 85", 300), "≥ 85 %", "5 мин"),
                ], unit="%", keys=FILESYSTEM, objects=("node", "mountpoint"), panel=46, expected=desired)


def visual_panels():
    def metric(name):
        return aggregate(fresh(selector(name, f'job="$job",{SELECTED_NODE}')), NODE)

    def history(expr):
        return [{"refId": "A", "expr": expr, "datasource": DS, "range": True,
                 "instant": False, "format": "time_series", "legendFormat": "{{node}}"}]

    exporter = metric("up")
    connection = match(metric("pg_up"), "and", f"({exporter} == 1)", NODE)
    state = f"(({connection}) + 1) or ({exporter} == 0)"
    availability = {
        "id": 2, "type": "state-timeline", "title": "[M04] Доступность PostgreSQL по узлам",
        "description": "Цвет полосы показывает результат подключения в каждый момент времени. Пропуски означают отсутствие свежих измерений.",
        "datasource": DS, "gridPos": {"x": 0, "y": 0, "w": 24, "h": 5}, "targets": history(state),
        "options": {"mergeValues": True, "showValue": "auto", "rowHeight": 0.8,
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}},
        "fieldConfig": {"defaults": {"custom": {"spanNulls": False, "fillOpacity": 85},
                         "color": {"mode": "thresholds"},
                         "mappings": [{"type": "value", "options": {
                             "0": {"text": "Сбой сбора", "color": "orange", "index": 0},
                             "1": {"text": "Нет подключения к БД", "color": "red", "index": 1},
                             "2": {"text": "PostgreSQL доступен", "color": "green", "index": 2},
                         }}]}, "overrides": []},
    }

    def trend(panel_id, title, name, x, unit, axis, warning, critical):
        expr = match(metric(name), "and", f"({connection} == 1)", NODE)
        defaults = {"unit": unit, "min": 0, "decimals": 1 if unit == "percent" else 0,
                    "color": {"mode": "palette-classic"},
                    "thresholds": {"mode": "absolute", "steps": [
                        {"color": "green", "value": None}, {"color": "orange", "value": warning},
                        {"color": "red", "value": critical}]},
                    "custom": {"axisLabel": axis, "fillOpacity": 12, "lineWidth": 2,
                               "spanNulls": False, "thresholdsStyle": {"mode": "dashed"}}}
        if unit == "percent":
            defaults["max"] = 100
        return {"id": panel_id, "type": "timeseries", "title": title, "datasource": DS,
                "gridPos": {"x": x, "y": 5, "w": 12, "h": 9}, "targets": history(expr),
                "fieldConfig": {"defaults": defaults, "overrides": []},
                "options": {"tooltip": {"mode": "multi"},
                            "legend": {"displayMode": "table", "placement": "bottom",
                                       "showLegend": True, "calcs": ["lastNotNull", "max"]}}}

    return [availability,
            trend(3, "[M24] Занято подключений, % от лимита", "pgcls_sess_conn_used_pct", 0,
                  "percent", "% от max_connections", 80, 95),
            trend(4, "[M26] Очередь блокировок", "pgcls_sess_locks_not_granted", 12,
                  "short", "Ожидающие блокировки", 1, 10)]


def patroni_etcd_panels(start_y):
    source = json.loads((ROOT / "grafana/dashboards/pg-cluster.json").read_text())
    panels = {panel["id"]: panel for panel in source["panels"]}
    section = panels[25]
    original_y = section["gridPos"]["y"]
    section["title"] = "Patroni и etcd · $pg_cluster"
    section["gridPos"]["y"] = start_y
    result = [section]

    # Include the two HA summary cards from the cluster overview above the original section.
    for column, panel_id in enumerate((18, 23)):
        card = panels[panel_id]
        card["gridPos"].update(x=column * 12, w=12, y=start_y + 1)
        result.append(card)
    summary_height = max(card["gridPos"]["h"] for card in result[1:])
    for panel_id in range(26, 37):
        panel = panels[panel_id]
        # Recovery pause is a SQL-exporter metric inside the Patroni section.
        for target in panel.get("targets", []):
            target["expr"] = target["expr"].replace("pgcls_node_recovery_paused{",
                                                    'pgcls_node_recovery_paused{job="$job",')
        panel["gridPos"]["y"] += start_y + summary_height - original_y
        result.append(panel)
    return result


def generate(profiles):
    rules = Dashboard()
    build_checks(rules, profiles)
    panels = visual_panels()
    panels.extend(patroni_etcd_panels(max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in panels)))
    incidents_y = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in panels)
    # A new Grafana row keeps the table visible when Patroni and etcd are collapsed.
    panels.append({"id": 37, "type": "row", "title": "Инциденты", "collapsed": False,
                   "gridPos": {"x": 0, "y": incidents_y, "w": 24, "h": 1}, "panels": []})
    columns = {"status": "Статус", "check": "Проверка", "pg_cluster": "Кластер", "object": "Объект",
               "reading": "Сейчас", "threshold": "Порог", "window": "Окно"}
    # The hidden sort key keeps critical rows at the top regardless of the datasource row order.
    severity = {name: {"text": name, "color": color, "index": index}
                for index, (name, color) in enumerate([(CRITICAL[1], "red"), (WARNING[1], "orange"),
                  (UNKNOWN[1], "yellow"), (EVENT[1], "blue"), (CONFIG[1], "yellow"),
                  (OK[1], "green"), (NA[1], "text"), (EMPTY[1], "green")])}
    table = {"id": 1, "type": "table",
             "title": "[M01–M10, M12–M13, M19, M24, M26, M37–M38, M41] Инциденты · $pg_cluster / $node",
             "datasource": DS,
             "description": "Оценка на конец выбранного периода. Режим «Все проверки» показывает наблюдаемые штатные состояния.",
             "gridPos": {"x": 0, "y": incidents_y + 1, "w": 24, "h": 14}, "targets": rules.targets,
             "transformations": [
                 {"id": "filterFieldsByName", "options": {"include": {"names": [
                     *columns, "sort_key", "detail", "node", "db_name"]}}},
                 {"id": "merge", "options": {}},
                 {"id": "sortBy", "options": {"sort": [{"field": "sort_key", "desc": False}, {"field": "object", "desc": False}]}},
                 {"id": "calculateField", "options": {"alias": "row_index", "mode": "index"}},
                 {"id": "filterByValue", "options": {"match": "any", "type": "include", "filters": [
                     {"fieldName": "status", "config": {"id": "notEqual", "options": {"value": EMPTY[1]}}},
                     {"fieldName": "row_index", "config": {"id": "equal", "options": {"value": 0}}},
                 ]}},
                 {"id": "organize", "options": {"excludeByName": {name: True for name in
                     ("Time", "sort_key", "row_index", "etcd_node", "application_name",
                      "client_addr", "slot_name", "slot_type", "mountpoint")},
                  "indexByName": {name: index for index, name in enumerate(columns)}, "renameByName": columns}},
             ],
             "fieldConfig": {"defaults": {"decimals": 1, "noValue": "—", "custom": {"align": "auto"}},
                             "overrides": [
                                 {"matcher": {"id": "byName", "options": "Статус"}, "properties": [
                                     {"id": "mappings", "value": [{"type": "value", "options": severity}]},
                                     {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                 ]},
                                 {"matcher": {"id": "byName", "options": "Проверка"}, "properties": [
                                     {"id": "links", "value": [{"title": "Открыть подробности", "url":
                                         "/d/pg-cluster?${ds:queryparam}&${pg_cluster:queryparam}&"
                                         "${__url_time_range}&viewPanel=${__data.fields.detail}"
                                         "&${node:queryparam}"
                                         "&var-db_name=${__data.fields.db_name:percentencode}"}]},
                                 ]},
                                 {"matcher": {"id": "byRegexp", "options": "/^(detail|node|db_name)$/"}, "properties": [
                                     {"id": "custom.hidden", "value": True},
                                     {"id": "noValue", "value": ""},
                                 ]},
                             ]},
             "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}}
    job_query = 'label_values(pg_up{pg_cluster!=""}, job)'
    cluster_query = 'label_values(up{job="$job"}, pg_cluster)'
    node_query = 'label_values(up{job="$job", pg_cluster="$pg_cluster"}, node)'
    return {"uid": "pg-incidents", "title": "PostgreSQL — инциденты", "schemaVersion": 39, "version": 1,
            "timezone": "browser", "editable": True, "tags": ["postgresql", "incidents"],
            "time": {"from": "now-1h", "to": "now"}, "refresh": "30s", "timepicker": {},
            "links": [{"title": "Состояние кластера", "type": "link", "icon": "dashboard", "targetBlank": False,
                       "url": "/d/pg-cluster", "keepTime": True, "includeVars": True}],
            "templating": {"list": [
                {"name": "ds", "type": "datasource", "label": "Источник данных", "query": "prometheus",
                 "refresh": 1, "current": {"text": "VictoriaMetrics", "value": "victoriametrics"}},
                {"name": "job", "type": "query", "label": "Job", "datasource": DS,
                 "description": "Источник метрик PostgreSQL для выбранного кластера и узла.",
                 "definition": job_query, "query": job_query, "refresh": 2, "sort": 1,
                 "multi": False, "includeAll": False, "current": {"text": "postgres", "value": "postgres"}},
                {"name": "pg_cluster", "type": "query", "label": "Кластер / сервер", "datasource": DS,
                 "definition": cluster_query, "query": cluster_query, "refresh": 2, "sort": 1},
                {"name": "node", "label": "Узел", "type": "query", "datasource": DS,
                 "definition": node_query, "query": node_query, "refresh": 2, "sort": 1,
                 "multi": False, "includeAll": False, "hide": 0, "current": {}, "options": []},
                {"name": "show_all", "type": "custom", "label": "Показывать",
                 "query": "Инциденты : 0,Все проверки : 1", "current": {"text": "Инциденты", "value": "0"},
                 "options": [{"text": "Инциденты", "value": "0", "selected": True},
                             {"text": "Все проверки", "value": "1", "selected": False}]},
            ]}, "panels": [*panels, table]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, help="optional cluster profiles JSON")
    parser.add_argument("--output", type=Path, default=ROOT / "grafana/dashboards/pg-incidents.json")
    args = parser.parse_args()
    profiles = json.loads(args.profiles.read_text()) if args.profiles else {}
    args.output.write_text(json.dumps(generate(profiles), ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
