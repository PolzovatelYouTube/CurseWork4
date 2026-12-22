"""Reproduce the complete 1.5 sensitivity plan from saved observations.

No Django/database, data edits, cleanup operation or new application test run.
Fixed 98-row state from 2026-10-11 and a separate historical six-row trial.
Date classification is recomputed from actual original dates, never inferred
from aggregate counters. Historical evidence files are read-only inputs.
"""
import ast
import csv
import hashlib
import json
import math
import subprocess
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
BASE = ROOT / "docs/evidence/synthetic-demo-2026-10-11"
inputs = []


def read_json(path):
    inputs.append(path)
    return json.loads(path.read_text(encoding="utf-8"))


verification = read_json(BASE / "verification.json")
imported = read_json(BASE / "import-result.json")
truth = read_json(ROOT / "docs/fixtures/synthetic-demo-2026-10-11/ground-truth.json")
experiment = read_json(ROOT / "docs/evidence/test-run-2-5/experiment.json")
expanded = read_json(ROOT / "docs/evidence/results-2-6-expanded.json")
config = imported["before_snapshot"]["configuration_values"]
before = verification["before_snapshot"]
after = verification["after_snapshot"]
now = datetime.fromisoformat(after["metrics"]["measured_at"])

# Extract only the pure arithmetic function; no application imports or writes.
source = ROOT / "apps/quality/services.py"
inputs.append(source)
tree = ast.parse(source.read_text(encoding="utf-8"))
nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "index_components"]
assert len(nodes) == 1
namespace = {}
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
application_index = namespace["index_components"]


def parse_date(value):
    if not value:
        return None
    value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    # config/settings.py TIME_ZONE is Europe/Moscow; in 2024--2027 UTC+3.
    # This matches services._date -> timezone.make_aware for naive fixtures.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone(timedelta(hours=3)))
    return value.astimezone(timezone.utc)


raw_original = []
original_files = [ROOT / "docs/fixtures/experiment-suppliers.csv", ROOT / "docs/fixtures/ui-conflict-demo.csv"]
for path in original_files:
    inputs.append(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        raw_original.extend(dict(row) for row in csv.DictReader(stream))
assert len(raw_original) == before["records"] == 8
assert len(truth["records"]) == 90
all_rows = raw_original + truth["records"]
assert len(all_rows) == after["records"] == 98
for spec in truth["sources"]:
    path = ROOT / "docs/fixtures/synthetic-demo-2026-10-11" / spec["file"]
    inputs.append(path)
    assert len(path.read_bytes()) == spec["bytes"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == spec["sha256"]

for path, saved in zip(original_files, before["metrics"]["files"]):
    assert hashlib.sha256(path.read_bytes()).hexdigest() == saved["sha256"]
    assert len(path.read_bytes()) == saved["bytes"]
six_path = original_files[0]
assert len(six_path.read_bytes()) == experiment["file_bytes_before"] == experiment["file_bytes_after"] == 429
assert hashlib.sha256(six_path.read_bytes()).hexdigest() == experiment["dataset_sha256"]


def date_counts(rows, moment, days):
    result = {k: 0 for k in ("current", "stale", "unknown_date", "future_date")}
    for row in rows:
        date = parse_date(row.get("source_updated_at"))
        key = ("unknown_date" if date is None else "future_date" if date > moment
               else "stale" if date < moment - timedelta(days=days) else "current")
        result[key] += 1
    assert sum(result.values()) == len(rows)
    return result


for state, rows in ((before, raw_original), (after, all_rows)):
    # All 98 original dates and the fixed t reproduce the saved partition.
    assert date_counts(rows, now, config["stale_days"]) == {
        k: state["metrics"]["record_counts"][k] for k in ("current", "stale", "unknown_date", "future_date")}


def index(n, b, counters, parameters):
    for group in ("weights", "quality_weights"):
        assert all(v >= 0 for v in parameters[group].values())
        assert math.isclose(sum(parameters[group].values()), 1, abs_tol=1e-12)
    w = {k: Fraction(str(v)) for k, v in parameters["weights"].items()}
    q = {k: Fraction(str(v)) for k, v in parameters["quality_weights"].items()}
    budget = Fraction(str(parameters["volume_budget_bytes"]))
    scores = {"volume": max(Fraction(0), 1-min(Fraction(b)/budget, Fraction(1))),
              "redundancy": 1-Fraction(counters["duplicate"], n),
              "relevance": Fraction(counters["current"], n),
              "quality": 1-sum(q[k]*Fraction(counters[k], n) for k in q)}
    value = 100*sum(w[k]*scores[k] for k in w)
    _, _, app_value = application_index(n, b, counters, SimpleNamespace(**parameters))
    assert math.isclose(float(value), app_value, abs_tol=1e-10)
    return {"index": float(value), "exact_index_fraction": str(value),
            "scores": {k: float(v) for k, v in scores.items()}}


def normalize_changed(group, name, factor):
    result = {k: Fraction(str(v))*(factor if k == name else 1) for k, v in group.items()}
    denominator = sum(result.values())
    return {k: float(v/denominator) for k, v in result.items()}


def days_changed(days, factor):
    return max(1, int((Decimal(days)*Decimal(str(float(factor)))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def unused_files(files, moment, days):
    counts = {"unused": 0, "unknown_access": 0, "future_access": 0}
    for file in files:
        date = parse_date(file.get("accessed"))
        counts["unknown_access"] += date is None
        counts["future_access"] += bool(date and date > moment)
        counts["unused"] += bool(date and date <= moment and date < moment-timedelta(days=days))
    return {**counts, "files": len(files), "unused_ratio": counts["unused"]/len(files) if files else None}


def matrix(label, rows, state, parameters, moment, files=None):
    n, b = state["records"], state["bytes"]
    counts = state["counts"]
    initial = index(n, b, counts, parameters)
    variants = [("baseline", "none", 1, deepcopy(parameters))]
    equal = deepcopy(parameters)
    equal["weights"] = {k: 0.25 for k in parameters["weights"]}
    variants.append(("equal_external", "weights", None, equal))
    for group in ("weights", "quality_weights"):
        for name in parameters[group]:
            for factor in (Fraction(4,5), Fraction(6,5)):
                variant = deepcopy(parameters)
                variant[group] = normalize_changed(parameters[group], name, factor)
                variants.append((f"{group}_{name}_{float(factor)}", group+"."+name, float(factor), variant))
    for name in ("volume_budget_bytes", "stale_days", "unused_days"):
        for factor in (Fraction(4,5), Fraction(1), Fraction(6,5)):
            variant = deepcopy(parameters)
            variant[name] = (int(Fraction(parameters[name])*factor) if name == "volume_budget_bytes"
                             else days_changed(parameters[name], factor))
            variants.append((f"{name}_{float(factor)}", name, float(factor), variant))
    result = []
    for case, changed, factor, variant in variants:
        counters = {**counts, **date_counts(rows, moment, variant["stale_days"])}
        record = {"case": case, "changed_parameter": changed, "factor": factor,
                  "parameters": variant, "counts": counters, **index(n, b, counters, variant)}
        record["delta_from_baseline_points"] = record["index"]-initial["index"]
        if files is not None:
            record["file_diagnostics"] = unused_files(files, moment, variant["unused_days"])
        else:
            record["file_diagnostics"] = {"status": "not_saved_for_historical_six_row_trial"}
        result.append(record)
    return {"label": label, "rows": n, "bytes": b, "measured_at": moment.isoformat(),
            "variant_count": len(result), "baseline": initial,
            "index_min": min(x["index"] for x in result), "index_max": max(x["index"] for x in result),
            "variants": result}


expanded_parameters = {k: deepcopy(config[k]) for k in ("weights", "quality_weights", "volume_budget_bytes", "stale_days", "unused_days")}
historical_parameters = {**deepcopy(expanded_parameters), "volume_budget_bytes": 1000000}
main = matrix("fixed_saved_98_SourceRecord", all_rows,
              {"records": after["records"], "bytes": after["bytes"], "counts": after["metrics"]["record_counts"]},
              expanded_parameters, now, after["metrics"]["files"])
small = matrix("separate_historical_6_SourceRecord", raw_original[:6],
               {"records": 6, "bytes": 429, "counts": experiment["counts_before"]},
               historical_parameters, datetime.fromisoformat(experiment["fixed_now"]))
assert math.isclose(main["baseline"]["index"], after["index"], abs_tol=1e-10)
assert math.isclose(small["baseline"]["index"], experiment["index_before"], abs_tol=1e-10)
assert experiment["counts_before"] == experiment["counts_after"]

for item in main["variants"]:
    parameters = item["parameters"]
    counters_before = {**before["metrics"]["record_counts"], **date_counts(raw_original, now, parameters["stale_days"])}
    value_before = index(8, before["bytes"], counters_before, parameters)["index"]
    item["saved_8_row_comparison_same_t"] = {
        "index": value_before, "addition_delta_points": item["index"]-value_before,
        "interpretation": "composition_change_from_8_to_98_rows_not_cleanup_effect"}
for item in small["variants"]:
    item["raw_index_after_merge"] = item["index"]
    item["merge_delta_points"] = 0

forecasts = [{"scenario": "observed_baseline", "status": "saved_observation",
              "projection_counts": after["metrics"]["record_counts"], "index": after["index"], "delta_points": 0}]
for projection in expanded["forecasts"]:
    projected = index(98, 28951, projection["projection_counts"], expanded_parameters)["index"]
    assert math.isclose(projected, projection["index"], abs_tol=1e-10)
    forecasts.append({"scenario": projection["id"], "status": projection["status"],
                      "projection_counts": projection["projection_counts"],
                      "index": projected, "delta_points": projected-after["index"]})

inputs.append(Path(__file__).resolve())
inputs.append(ROOT / "config/settings.py")
artifact = {
    "calculated_at_utc": datetime.now(timezone.utc).isoformat(),
    "status": "offline_recalculation_of_saved_states_no_new_database_trial",
    "database_access": False, "source_data_changed": False, "new_application_test_runs": 0,
    "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
    "input_sha256": {str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest() for p in dict.fromkeys(inputs)},
    "date_interpretation": "Naive source dates use Europe/Moscow (UTC+3 in fixture range); aware dates converted to UTC.",
    "sensitivity_rule": "One weight at a time times 0.8/1.2, normalize group to one; equal external weights; budget and each period times 0.8/1/1.2; half-day up.",
    "six_row_file": {"bytes": 429, "sha256": experiment["dataset_sha256"], "review_claim_439_bytes_confirmed": False},
    "main_98": main, "separate_historical_6": small, "conditional_forecast_counters_98": forecasts,
    "limits": ["Index is SourceRecord-based; does not measure GoldenSupplier quality.",
               "All observed source rows and stored import files are retained; no actual cleanup or physical storage/energy saving is established.",
               "Changes from 8 to 98 records measure composition and denominator changes.",
               "Forecast counts and duplicate grouping are conditional, not achieved by editing real records.",
               "Unchanged date counts at 292/365/438 days apply only to this fixed fixture distribution.",
               "Dates of file access were saved for 98-row state; not for isolated historical six-row trial."]}
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "sensitivity-results.json").write_text(json.dumps(artifact, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")


def ru(value, places=6):
    return f"{value:.{places}f}".replace(".", ",")


def pair_variants(prefix):
    return [next(v for v in main["variants"] if v["case"] == prefix+suffix) for suffix in ("_0.8", "_1.2")]


lines = [
    "# Расчёты для доработки подразделов 1.5, 2.2, 2.5 и 2.6",
    "",
    "## Статус и происхождение",
    "",
    "Это новый воспроизводимый расчёт по сохранённым измерениям 11.10.2026; доступ к базе и новые тестовые прогоны не выполнялись. Исторические протоколы не изменены. Расчёт `calculate-sensitivity.py` формирует `sensitivity-results.json`; в JSON сохранены хеши входов, конфигурации, исходные счётчики, все 27 вариантов для 98 записей и отдельные 27 вариантов для прежнего шестистрочного эксперимента. Даты обновления восстановлены из двух CSV и разметки 90 добавленных записей, даты обращений — из сохранённого снимка №4. Наивные даты интерпретированы как Europe/Moscow (UTC+3), как при исходном импорте.",
    "",
    "## Текст для окончания 1.5",
    "",
    "Запланированный анализ чувствительности выполнен для фиксированного состояния из 98 исходных записей и шести учтённых файлов. Результаты поочерёдного изменения весов, бюджета и периодов приведены в 2.6. Расчёт сохраняет состав данных и момент оценки; он характеризует устойчивость свёртки и не является дополнительным экспериментом очистки.",
    "",
    "## Текст и таблицы для 2.6",
    "",
    "Анализ чувствительности выполнен при N = 98, B = 28 951 байт и фиксированном моменте t = 11.10.2026, 19:53:41 UTC. Базовая конфигурация имеет B₀ = 104 857 600 байт, периоды обновления и обращений по 365 суток. В каждом варианте изменялся один параметр: выбранный внешний или внутренний вес умножался на 0,8 либо 1,2, после чего вся соответствующая группа нормировалась до суммы 1. Исходные реквизиты и даты сохранялись. Значения индекса представлены до шести десятичных знаков для независимой сверки; интерпретируется величина изменения, а не число напечатанных знаков.",
    "",
    "Таблица — Чувствительность индекса к весам при фиксированном составе 98 записей",
    "",
    "| Изменяемый вес | Индекс при −20 % | Сдвиг, баллы | Индекс при +20 % | Сдвиг, баллы |",
    "| --- | ---: | ---: | ---: | ---: |",
]
labels = [("weights_volume", "Внешний: объём V"), ("weights_redundancy", "Внешний: избыточность R"),
          ("weights_relevance", "Внешний: актуальность A"), ("weights_quality", "Внешний: качество Q"),
          ("quality_weights_incomplete", "Внутренний: неполнота H"), ("quality_weights_invalid", "Внутренний: невалидность J"),
          ("quality_weights_conflict", "Внутренний: противоречивость K"), ("quality_weights_anomaly", "Внутренний: аномалии L")]
for prefix, label in labels:
    low, high = pair_variants(prefix)
    lines.append(f"| {label} | {ru(low['index'])} | {ru(low['delta_from_baseline_points'])} | {ru(high['index'])} | {ru(high['delta_from_baseline_points'])} |")
lines.extend([
    "",
    "При равных внешних весах индекс равен 84,559424 балла вместо 84,332593, то есть увеличивается на 0,226831 балла. Среди проверенных вариантов наибольшее абсолютное влияние оказывает внешний вес актуальности: уменьшение веса повышает индекс на 0,750253 балла, увеличение снижает на 0,692541. Причина — значение A = 0,663265 ниже остальных компонент. Общий диапазон составляет 83,640052–85,082846 балла; это не доверительный интервал. Проверка не подтверждает оптимальность выбранных весов и применима к данному набору.",
    "",
    "Таблица — Чувствительность к бюджету и периодам",
    "",
    "| Параметр | При множителе 0,8 | При 1,0 | При 1,2 | Результат |",
    "| --- | --- | --- | --- | --- |",
    "| B₀, байт | 83 886 080 | 104 857 600 | 125 829 120 | Индекс 84,331558 / 84,332593 / 84,333283 |",
    "| Период обновления, суток | 292 | 365 | 438 | Актуальных 65, устаревших 14, неизвестных дат 11, будущих 8 во всех вариантах; индекс 84,332593 |",
    "| Период обращений, суток | 292 | 365 | 438 | Файлов без недавних обращений 0 из 6 во всех вариантах; неизвестных и будущих дат обращений 0; индекс 84,332593 |",
    "",
    "Пересчёт периодов использует исходные даты, а не предполагаемую зависимость готовых счётчиков от длительности. Одинаковые результаты вызваны отсутствием дат, пересекающих границы интервалов 292–438 суток. Поэтому данный набор не показывает изменения состава актуальных записей внутри выбранного диапазона. Период обращений непосредственно в индекс не входит: проверен отдельный диагностический показатель файлов. Небольшое влияние B₀ связано с тем, что B составляет около 0,028 % исходного бюджета.",
    "",
    "Во всех проверенных конфигурациях индекс состояния из 98 записей превышает индекс прежних восьми записей при той же конфигурации и фиксированном t; разность составляет от 3,622085 до 6,053038 балла. Это устойчивость результата добавления данных к выбранным настройкам, а не подтверждение эффекта очистки. В отдельном шестистрочном эксперименте индекс исходных записей до и после согласования эталона остаётся одинаковым при всех вариантах: вмешательство сохраняет реквизиты исходных записей, даты и файлы.",
    "",
    "Для проверки сценарных прогнозов раскрыты счётчики, непосредственно подставляемые в индекс. Во всех строках N = 98, B = 28 951 байт и D = 15 сохраняются. H обозначает неполноту, J — невалидность, K — противоречивость, L — аномалии; C — число актуальных исходных записей.",
    "",
    "Таблица — Исходные и условные счётчики сценариев",
    "",
    "| Состояние | C | H | J | K | L | Индекс, баллы |",
    "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
])
forecast_labels = {"observed_baseline": "Наблюдаемое исходное", "merge_only": "Только согласование",
                   "relevance_only": "Условная актуализация", "quality_only": "Условное исправление качества",
                   "combined_conditional": "Условное совместное исправление"}
for item in forecasts:
    c = item["projection_counts"]
    lines.append("| "+forecast_labels[item["scenario"]]+" | "+" | ".join(str(c[k]) for k in ("current", "incomplete", "invalid", "conflict", "anomaly"))+" | "+ru(item["index"])+" |")
lines.extend([
    "",
    "Актуализация предполагает также нулевые счётчики устаревших, неизвестных и будущих дат; аномалия нулевого идентификатора сохраняется (L = 1). Исправление качества при неизменных датах оставляет 8 будущих дат и L = 8. Совместный сценарий устраняет обе причины аномалии и даёт L = 0. Нулевая идентификация и будущая дата пересекаются у одной записи, поэтому совместный эффект превышает сумму двух отдельных эффектов на 0,040816 балла. Счётчики разных дефектов нельзя складывать как число отдельных записей.",
    "",
    "Предполагаемые изменения реквизитов и дат не выполнялись. Сохранение D после исправления атрибутов является условием расчёта, поскольку новый отпечаток может изменить группы повторов. Ни один сценарий не удаляет файлов; прогноз освобождения файловых байтов равен нулю. Коэффициенты стоимости и энергии не заданы, поэтому эти оценки для расширенного набора не рассчитываются.",
    "",
    "## Уточнение 2.5 и шестистрочного эксперимента",
    "",
    "Размер `experiment-suppliers.csv` равен 429 байт, SHA-256: `232ca1ba395c0d6ac649646295ffd0df0255db3826269cc57b27f25e317634bc`. Размер подтверждён непосредственным чтением файла и совпадает с `test-run-2-5/experiment.json`, `summary.json` и сохранёнными снимками. Упоминание 439 байт в рецензии не подтверждается. Базовый индекс этого эксперимента равен 74,493565; его бюджет 1 000 000 байт отличается от бюджета расширенной демонстрации.",
    "",
    "Согласование в историческом эксперименте подтверждает создание одного действующего эталона для трёх записей Atlas и отклонение ложной пары по общему email. Это результат консолидации размеченной группы. Остальные три исходные записи не превращены этим сценарием в самостоятельные эталоны; число 1 нельзя представлять как итоговую дедупликацию всех шести записей. Дефекты исходного слоя остаются: D = 1, C = 3, H = 1, J = 2, K = 3, L = 1; B = 429 байт, Iэ = 74,493565 до и после.",
    "",
    "## Отдельный опыт согласования и оставшиеся ограничения",
    "",
    "Историческая демонстрация 90 новых записей содержит 66 условных сущностей в разметке, 46 внутренних предложенных пар (TP = 36, FP = 10, FN = 0), но не содержит решений по новым кандидатам. Она сохраняет этот исторический статус. Позднейший изолированный прогон текущей версии выполнен отдельно и сохранён в `implementation-experiment-final.json`; независимый пересчёт его фактических связей — в `golden-metrics-verification-final.json`. Эти файлы подтверждают результат нового согласования, не подменяя состояние прежней демонстрации. Индекс SourceRecord нельзя объявлять показателем качества GoldenSupplier. Отдельные карточки для одиночных записей этим сценарием не создаются; разметка сущностей не устанавливает достоверный адрес или контакт.",
    "",
    "Протокол `test-run-2-5` подтверждает 164 успешных автоматических теста и 34,773 с по журналу (39,459 с с созданием и удалением тестовой БД). Эти числа относятся к конкретному сохранённому запуску прежней версии. После изменения кода их следует сопровождать новым отдельным протоколом, а не переносить как результат новой версии.",
])
(OUT / "calculation-text.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
print(json.dumps({"saved_98_base": main["baseline"], "saved_98_range": [main["index_min"], main["index_max"]],
                  "six_row_bytes": 429, "variants_each": main["variant_count"],
                  "six_row_range": [small["index_min"], small["index_max"]]}, ensure_ascii=False))
