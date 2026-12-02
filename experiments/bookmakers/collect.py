import argparse
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import sqlite3
import json
import logging
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from config import DATABASE, HOME_URL, OUTPUTS
from storage import connect, save

LOG = logging.getLogger(__name__)


def timestamp(value, require_zone=False):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        if require_zone:
            raise ValueError("В observed_at требуется смещение UTC")
        if "T" not in value and " " not in value:
            raise ValueError("Для kickoff требуется дата со временем либо null")
        return parsed.isoformat()
    return parsed.astimezone(timezone.utc).isoformat()


def validate(record):
    if not isinstance(record, dict):
        raise ValueError("Запись должна быть JSON-объектом")
    for key in ("home", "away", "kickoff_raw", "observed_at"):
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError(f"Требуется непустое поле {key}")
    for key in ("external_id", "url", "timezone", "kickoff"):
        if record.get(key) is not None and (
            not isinstance(record[key], str) or not record[key].strip()
        ):
            raise ValueError(f"{key}: ожидается строка либо null")
    if not (record.get("external_id") or record.get("url")):
        raise ValueError("Требуется наблюдаемый external_id или URL карточки")
    if record.get("url"):
        url = urlsplit(record["url"])
        if url.scheme != "https" or url.netloc != urlsplit(HOME_URL).netloc or url.path in ("", "/"):
            raise ValueError("Требуется HTTPS URL карточки на olimpbet.kz")
    record["observed_at"] = timestamp(record["observed_at"], require_zone=True)
    if record.get("kickoff"):
        record["kickoff"] = timestamp(record["kickoff"])
    if record["home"] == record["away"]:
        raise ValueError("Хозяева и гости совпадают")
    if "odds" not in record:
        return
    if not isinstance(record["odds"], list):
        raise ValueError("odds должен быть массивом")
    for row in record["odds"]:
        if not isinstance(row, dict):
            raise ValueError("Строка odds должна быть JSON-объектом")
        for key in ("market", "outcome"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError(f"Требуется непустое поле odds.{key}")
        for key in ("market_group", "price", "line", "period"):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise ValueError(f"odds.{key}: ожидается строка либо null")
        if row.get("price") is not None:
            try:
                price = Decimal(row["price"].replace(",", "."))
            except InvalidOperation as exc:
                raise ValueError("Некорректный коэффициент") from exc
            if not price.is_finite() or price <= 0:
                raise ValueError("Некорректный коэффициент")


def write_json(name, value):
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    path = OUTPUTS / name
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def export_data(db):
    schedule = [dict(row) for row in db.execute(
        """SELECT c.sport, c.country, c.name AS competition, m.id AS match_id, e.home, e.away,
                  m.kickoff, m.first_seen, e.last_seen AS observed_at, e.kickoff_raw, e.timezone,
                  e.external_id, e.url
           FROM bookmaker_events e JOIN matches m ON m.id=e.match_id
           JOIN competitions c ON c.id=m.competition_id ORDER BY m.kickoff, m.id"""
    )]
    odds = [dict(row) for row in db.execute(
        """SELECT s.id AS snapshot_id, e.match_id, b.name AS bookmaker, s.run_id, s.observed_at,
                  s.source_url, s.market_count, s.odds_count
           FROM odds_snapshots s JOIN bookmaker_events e ON e.id=s.event_id
           JOIN bookmakers b ON b.id=e.bookmaker_id ORDER BY s.id"""
    )]
    for snapshot in odds:
        snapshot["odds"] = [dict(row) for row in db.execute(
            """SELECT market_group, market, outcome, price, line, period FROM odds
               WHERE snapshot_id=? ORDER BY id""", (snapshot["snapshot_id"],),
        )]
    write_json("schedule.json", schedule)
    write_json("odds.json", odds)
    return schedule, odds


def main():
    parser = argparse.ArgumentParser(description="Офлайн-импорт наблюдений АПЛ Olimpbet")
    parser.add_argument("input", nargs="?", type=Path, help="Файл JSON для ручного импорта")
    parser.add_argument("--run-id", help="ID исходного запуска для продолжения импорта")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_id = args.run_id or str(uuid4())
    LOG.info("Запуск %s", run_id)
    started = monotonic()
    errors = []
    processed = {}
    records = []
    interrupted = False
    if args.input:
        try:
            records = json.loads(args.input.read_text(encoding="utf-8-sig"))
            if not isinstance(records, list):
                raise ValueError("Ожидается JSON-массив")
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    with closing(connect(DATABASE)) as db:
        try:
            for index, record in enumerate(records, start=1):
                record_started = monotonic()
                try:
                    validate(record)
                    event_id = save(db, record, run_id)
                    processed[event_id] = round(monotonic() - record_started, 6)
                except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
                    LOG.error("Запись %s — %s", index, exc)
                    errors.append({"record": index, "message": str(exc)})
        except KeyboardInterrupt:
            interrupted = True
            LOG.warning("Импорт прерван. Продолжение с --run-id %s", run_id)
        schedule, odds = export_data(db)
        write_json("import_report.json", {
            "mode": "manual_import",
            "run_id": run_id,
            "interrupted": interrupted,
            "competitions_in_database": db.execute("SELECT count(*) FROM competitions").fetchone()[0],
            "matches_in_database": len({event["match_id"] for event in schedule}),
            "teams_in_database": db.execute("SELECT count(*) FROM teams").fetchone()[0],
            "card_snapshots_in_run": [snapshot for snapshot in odds if snapshot["run_id"] == run_id],
            "import_seconds_by_event": processed,
            "total_seconds": round(monotonic() - started, 6),
            "error_count": len(errors),
            "errors": errors,
        })
    return 130 if interrupted else int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
