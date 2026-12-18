"""Bounded deterministic repairs for a new plan. No model calls, purchases or database writes."""
from copy import deepcopy
from decimal import Decimal

from jsonschema import ValidationError

from app.design.stages import SOURCE, work_plan_handler
from app.planning.stages import schedule_handler
from app.procurement.service import merge_sources
from app.procurement.stages import estimate_handler, load, procurement_handler
from contracts.handoff import call_stage, make_context
from contracts.validate import DEPENDENCIES, validate_bundle

MAX_ATTEMPTS = 3

# Only locally generated codes can authorize a rebuild. A model's LLM_* code,
# owner name or explanation alone never authorizes changes.
ROUTES = {
    "work_plan": {
        "LAMINATE_QUANTITY", "PAINT_QUANTITY", "SURFACE_QUANTITY", "LABOR_RULE",
        "WASTE_RULE", "TECH_DEPENDENCY", "DRYING_RULE",
    },
    "procurement": {"PACK_QUANTITY", "PURCHASE_PRICE", "DELIVERY_RATE", "UNIT_MISMATCH"},
    "estimate": {
        "LINE_AMOUNT", "MISSING_LINE", "DUPLICATE_LINE", "EXTRA_LINE", "RESERVE_RULE",
        "TOTALS", "BUDGET_STATUS", "FALSE_KNOWN_TOTAL",
    },
    "schedule": {
        "TECHNOLOGICAL_WAIT", "BEFORE_DELIVERY", "WORKING_HOURS", "CREW_OVERLAP",
        "SCHEDULE_INTERVAL", "SCHEDULE_COVERAGE", "FINISH_WITH_WAIT", "DEADLINE_STATUS",
    },
}
ROLES = {"work_plan": "Технолог", "procurement": "Снабженец",
         "estimate": "Сметчик", "schedule": "Планировщик"}
NOTES = {
    "unchanged": "Программных ошибок для исправления нет.",
    "repaired": "Расчёт исправлен и повторно проверен. Оставшиеся замечания указаны в аудите.",
    "manual": "Нужно решение пользователя или ответственного участника. Исходный расчёт сохранён.",
    "design": "Дизайнеру нужно уточнить обязательное пожелание. Подтвердите изменения и заново выберите концепцию.",
    "no_progress": "Повторная проверка не подтвердила улучшение. Сохранён исходный расчёт.",
    "limit": "Достигнут предел исправлений. Сохранён исходный расчёт.",
    "invalid": "Исправление не прошло проверку данных или договора. Сохранён исходный расчёт.",
}


def _documents(bundle):
    return {a["kind"]: a for a in bundle["artifacts"]}


def _blocking(review):
    return {f["code"] for f in review["view"]["findings"] if f["severity"] == "blocking"}


def _summary(review):
    docs = _documents(review["bundle"])
    return dict(blocking=sorted(_blocking(review)),
                total_minor=docs["estimate"]["payload"].get("total_minor"),
                finish_at=docs["schedule"]["payload"].get("finish_at"))


def _choices(proc):
    return {p["requirement_id"]: p["offer_id"] for p in proc["purchases"]}


def _rebuild(bundle, target):
    """Replace the responsible stage and only its transitive dependants."""
    candidate = deepcopy(bundle)
    docs = _documents(candidate)
    old = docs["procurement"]["payload"]
    choices = _choices(old)
    if len(choices) != len(old["purchases"]):
        raise ValueError("Ambiguous basket")
    if target == "work_plan":
        source_ids = docs[target]["source_ids"]
        if source_ids not in ([SOURCE["id"]], ["demo-rules"]):
            raise ValueError("Unsupported technology")
        candidate["sources"] = merge_sources(candidate["sources"], [SOURCE])
    if target != "schedule":
        rates = load("rates.json")
        candidate["sources"] = merge_sources(candidate["sources"], rates["sources"])
    changed = []
    for kind in ROUTES:
        if kind != target and not DEPENDENCIES[kind].intersection(changed):
            continue
        if kind == "work_plan":
            handler = work_plan_handler()
        elif kind == "procurement":
            handler = procurement_handler(choices, rates)
        elif kind == "estimate":
            handler = estimate_handler(rates)
        else:
            handler = schedule_handler()
        context = make_context(candidate, kind, list(docs.values()),
                               candidate["sources"], candidate["offers"])
        result, doc = call_stage(handler, context)
        if result["status"] != "ok":
            raise ValueError("Stage refused repair")
        if kind == "work_plan":
            # Never discard additional jobs or shorten a previously specified wait.
            if docs[kind]["payload"]["unsupported_requests"] != doc["payload"]["unsupported_requests"]:
                raise ValueError("Changed scope")
            tasks = doc["payload"]["tasks"]
            original = {t["id"]: t for t in docs[kind]["payload"]["tasks"]}
            if set(original) != {t["id"] for t in tasks}:
                raise ValueError("Changed scope")
            for task in tasks:
                prior = original[task["id"]]
                if not set(prior["predecessor_ids"]) <= set(task["predecessor_ids"]):
                    raise ValueError("Additional dependency")
                if Decimal(prior["wait_after_hours"]) > Decimal(task["wait_after_hours"]):
                    task["wait_after_hours"] = prior["wait_after_hours"]
        if kind == "procurement":
            rebuilt = doc["payload"]
            if _choices(rebuilt) != choices:
                raise ValueError("Changed basket")
            # A supplier's reported delay or unknown charge outranks catalogue defaults.
            deliveries = {d["supplier_id"]: d for d in old["deliveries"]}
            for delivery in rebuilt["deliveries"]:
                prior = deliveries[delivery["supplier_id"]]
                delivery["available_on"] = prior["available_on"]
                if prior["amount_minor"] is None:
                    delivery["amount_minor"] = None
        docs[kind] = doc
        changed.append(kind)
    candidate["artifacts"] = [a for k, a in docs.items() if k != "audit"]
    return candidate, changed


async def repair(initial, recheck, *, limit=MAX_ATTEMPTS):
    """Recheck each candidate, publishing only a completely validated correction."""
    attempts = []
    current = initial

    def stop(status):
        accepted = current if status == "repaired" else initial
        feedback = dict(status=status, message=NOTES[status], attempts=attempts)
        return {**accepted, "feedback": feedback}

    if not _blocking(initial):
        return stop("unchanged")
    while True:
        errors = _blocking(current)
        if "LOST_PREFERENCE" in errors:
            return stop("design")
        if not errors <= set().union(*ROUTES.values()):
            return stop("manual")
        if len(attempts) >= min(limit, MAX_ATTEMPTS):
            return stop("limit")
        target = next(k for k, codes in ROUTES.items() if errors & codes)
        step = dict(stage=target, role=ROLES[target], before=_summary(current),
                    codes=sorted(errors & ROUTES[target]), rebuilt=[], after=None)
        step["messages"] = [f["message"] for f in current["view"]["findings"]
                            if f["severity"] == "blocking" and f["code"] in step["codes"]]
        attempts.append(step)
        try:
            candidate, step["rebuilt"] = _rebuild(current["bundle"], target)
            current = await recheck(candidate)
            step["after"] = _summary(current)
            remaining = _blocking(current)
            if not remaining:
                validate_bundle(current["bundle"])
                return stop("repaired")
            if not remaining < errors:
                return stop("no_progress")
        except (ValueError, KeyError, TypeError, ArithmeticError, ValidationError):
            return stop("invalid")
