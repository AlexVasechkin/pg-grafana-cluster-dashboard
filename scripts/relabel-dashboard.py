#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Переименование ИМЁН ЛЕЙБЛОВ в дашборде Grafana под чужой datasource.

Зачем: у Grafana нет штатного маппинга лейблов — если в вашем хранилище кластер
называется `cluster`, а не `pg_cluster`, дашборд надо либо чинить на стороне сбора
(metric_relabel_configs — предпочтительно), либо переписать запросы. Этот скрипт
делает второе, не трогая имена метрик.

Что правится:
  * селекторы            pg_cluster="$pg_cluster"   → cluster="$pg_cluster"
  * агрегации            by (pg_cluster, node)      → by (cluster, instance)
                         and on(pg_cluster, node)   → and on(cluster, instance)
  * легенды              {{node}}                   → {{instance}}
  * переменные дашборда  label_values(up{...}, node) → label_values(up{...}, instance)
  * трансформации таблиц joinByField.byField, organize.renameByName/excludeByName/
                         indexByName — ключи, равные имени лейбла
  * описания панелей     те же вхождения в формулах внутри текста

Что НЕ правится намеренно:
  * имена метрик: `pgcls_node_is_primary`, `node_cpu_seconds_total`, `pgcls_db_*` —
    подстрока лейбла в имени метрики не является лейблом;
  * имена переменных дашборда: `$pg_cluster`, `$node`, `$db_name` остаются как есть,
    меняется только то, ЧТО они фильтруют. Поэтому ссылки вида
    `?var-pg_cluster=...` продолжают работать;
  * заголовки панелей и отображаемые имена колонок.

Использование:
  relabel-dashboard.py in.json out.json pg_cluster=cluster node=instance db_name=datname
  relabel-dashboard.py in.json out.json node=instance --job postgres=pg_exporter
"""
import io
import json
import re
import sys

# Поля, в которых может быть PromQL или запрос переменной
TEXT_FIELDS = {"expr", "query", "definition", "legendFormat", "description"}
# Ключи трансформаций, значения которых — имя поля (= имя лейбла)
FIELD_VALUE_KEYS = {"byField", "xField", "yField"}
# Ключи трансформаций, где имена лейблов лежат в КЛЮЧАХ словаря
FIELD_MAP_KEYS = {"renameByName", "excludeByName", "indexByName"}

AGG_FUNCS = r"(?:by|without|on|ignoring|group_left|group_right)"
AGG_RE = re.compile(r"(\b%s\s*\()([^()]*)(\))" % AGG_FUNCS)


def build_rules(mapping):
    rules = []
    for old, new in mapping.items():
        # селектор: pg_cluster="x", node=~"$node", db_name!="y"
        rules.append((re.compile(r"(?<![\w$.])%s(?=\s*(?:=~|!~|=|!=))" % re.escape(old)), new))
        # легенда: {{ node }}
        rules.append((re.compile(r"(\{\{\s*)%s(\s*\}\})" % re.escape(old)),
                      lambda m, new=new: m.group(1) + new + m.group(2)))
        # запрос переменной: label_values(<selector>, node)
        rules.append((re.compile(r"(label_values\s*\(.*,\s*)%s(\s*\))" % re.escape(old)),
                      lambda m, new=new: m.group(1) + new + m.group(2)))
    return rules


def fix_text(text, mapping, rules, stats):
    def agg(m):
        head, body, tail = m.group(1), m.group(2), m.group(3)
        out = []
        for tok in body.split(","):
            raw = tok.strip()
            if raw in mapping:
                stats["agg"] += 1
                out.append(tok.replace(raw, mapping[raw]))
            else:
                out.append(tok)
        return head + ",".join(out) + tail

    new_text = AGG_RE.sub(agg, text)
    for rx, rep in rules:
        if callable(rep):
            new_text, n = rx.subn(rep, new_text)
        else:
            new_text, n = rx.subn(rep, new_text)
        stats["text"] += n
    return new_text


def walk(obj, mapping, rules, stats):
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k in TEXT_FIELDS and isinstance(v, str):
                obj[k] = fix_text(v, mapping, rules, stats)
            elif k in FIELD_VALUE_KEYS and isinstance(v, str) and v in mapping:
                obj[k] = mapping[v]
                stats["field"] += 1
            elif k in FIELD_MAP_KEYS and isinstance(v, dict):
                obj[k] = {(mapping[kk] if kk in mapping else kk): vv for kk, vv in v.items()}
                stats["field"] += sum(1 for kk in v if kk in mapping)
            else:
                walk(v, mapping, rules, stats)
    elif isinstance(obj, list):
        for v in obj:
            walk(v, mapping, rules, stats)


def main(argv):
    if len(argv) < 4:
        print(__doc__)
        return 2
    src, dst = argv[1], argv[2]
    mapping, jobs = {}, {}
    rest = argv[3:]
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--job":
            i += 1
            o, n = rest[i].split("=", 1)
            jobs[o] = n
        else:
            o, n = a.split("=", 1)
            mapping[o] = n
        i += 1

    text = io.open(src, encoding="utf-8").read()
    d = json.loads(text)
    stats = {"text": 0, "agg": 0, "field": 0, "job": 0}
    walk(d, mapping, build_rules(mapping), stats)

    out = json.dumps(d, ensure_ascii=False, indent=2)
    for o, n in jobs.items():
        out, cnt = re.subn(r'job=(\\?")%s\1' % re.escape(o), lambda m, n=n: 'job=%s%s%s' % (m.group(1), n, m.group(1)), out)
        stats["job"] += cnt
    io.open(dst, "w", encoding="utf-8").write(out + "\n")

    print("%s → %s" % (src, dst))
    print("  лейблы: %s" % ", ".join("%s→%s" % kv for kv in mapping.items()))
    if jobs:
        print("  job:    %s" % ", ".join("%s→%s" % kv for kv in jobs.items()))
    print("  правок: в запросах/легендах %d, в агрегациях %d, в трансформациях %d, job %d"
          % (stats["text"], stats["agg"], stats["field"], stats["job"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
