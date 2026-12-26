"""Base de maintenance : équipements, historique réel (FAA SDR) et tickets.

Seul le serveur MCP y accède ; l'agent et l'API passent toujours par ses outils.
"""

from __future__ import annotations

import csv
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from maintidoc.maintenance.ata import chapter_name

PRIORITIES = ("basse", "normale", "haute", "critique")
STATUSES = ("ouvert", "en_cours", "clos")

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id TEXT PRIMARY KEY, make TEXT, model TEXT, serial TEXT,
    total_time INTEGER, total_cycles INTEGER, reports INTEGER DEFAULT 0, last_event TEXT
);
CREATE TABLE IF NOT EXISTS history (
    id TEXT PRIMARY KEY, equipment_id TEXT NOT NULL REFERENCES equipment(id), date TEXT NOT NULL,
    ata TEXT, part TEXT, part_number TEXT, condition TEXT, location TEXT, description TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_equipment ON history(equipment_id, date DESC);
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY, equipment_id TEXT NOT NULL REFERENCES equipment(id), title TEXT NOT NULL,
    description TEXT NOT NULL, priority TEXT NOT NULL, status TEXT NOT NULL, ata TEXT,
    created_at TEXT NOT NULL, created_by TEXT NOT NULL, approved_by TEXT, source TEXT NOT NULL,
    idempotency_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS tickets_status ON tickets(status, equipment_id);
CREATE TABLE IF NOT EXISTS ticket_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT NOT NULL REFERENCES tickets(id),
    at TEXT NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL, detail TEXT
);
"""

# Un rapport devient un ticket ouvert s'il dit qu'un travail est différé et n'en rapporte pas l'exécution.
_PENDING = re.compile(
    r"\b(DEFERRED|DMI|PENDING|AWAITING|(TO|WILL) BE (REPAIRED|REPLACED)|(PLACED|APPLIED|TRANSFERRED).{0,25}MEL)\b"
)
_DONE = re.compile(
    r"\b(REPLACED|R ?& ?R|R/R|R/I|REPAIRED|CLEARED|REMOVED AND|REINSTALLED|SWAPPED|RESET|"
    r"OPS (CHECK|CK|TEST)|TEST(ED)? (PASSED|GOOD|OK)|CHECKS? (GOOD|OK|NORMAL))\b"
)
_CRITICAL_CONDITIONS = ("SMOKE", "FIRE", "ENGINE SHUTDOWN", "FLAME")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def normalise_equipment_id(raw: str) -> str:
    """Accepte « n611sk », « N-611SK » ou « 611SK »."""
    clean = re.sub(r"[^A-Z0-9]", "", raw.upper())
    return clean if clean.startswith("N") else f"N{clean}"


def _int(value: str) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class UnknownEquipment(LookupError):
    pass


class MaintenanceDB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        try:
            with db:
                yield db
        finally:
            db.close()

    # --- Import des données publiques ----------------------------------------
    def import_sdr(self, csv_path: Path) -> dict[str, int]:
        """Importe un fichier annuel de la FAA. Rejouable : les rapports connus sont ignorés."""
        fleet: dict[str, dict[str, Any]] = {}
        events, tickets = [], []
        with csv_path.open(encoding="utf-8", errors="replace", newline="") as handle:
            for row in csv.DictReader(handle):
                registry, text = row["RegistryNNumber"].strip(), " ".join(row["Discrepancy"].split())
                if not registry or len(text) < 20:
                    continue
                try:
                    date = datetime.strptime(row["DifficultyDate"], "%m/%d/%Y").date().isoformat()
                except ValueError:
                    continue
                equipment_id = normalise_equipment_id(registry)
                aircraft = fleet.setdefault(equipment_id, {"date": ""})
                if date >= aircraft["date"]:
                    aircraft.update(
                        date=date,
                        make=row["AircraftMake"] or aircraft.get("make", ""),
                        model=row["AircraftModel"] or aircraft.get("model", ""),
                        serial=row["AircraftSerialNumber"] or aircraft.get("serial", ""),
                        time=_int(row["AircraftTotalTime"]) or aircraft.get("time"),
                        cycles=_int(row["AircraftTotalCycles"]) or aircraft.get("cycles"),
                    )
                report = row["OperatorControlNumber"].strip()
                ata, part = row["JASCCode"].strip(), row["PartName"].strip()
                condition = row["PartCondition"].strip()
                events.append(
                    (report, equipment_id, date, ata, part, row["PartNumber"].strip(), condition,
                     row["PartLocation"].strip(), text, "FAA SDR")
                )  # fmt: skip
                upper = text.upper()
                if _PENDING.search(upper) and not _DONE.search(upper):
                    title = " ".join(filter(None, [part or chapter_name(ata), condition])).capitalize()
                    critical = any(word in upper for word in _CRITICAL_CONDITIONS)
                    tickets.append(
                        (f"SDR-{report}", equipment_id, title, text, "haute" if critical else "normale",
                         "ouvert", ata, f"{date}T00:00:00+00:00", "FAA SDR", None, "FAA SDR", f"sdr:{report}")
                    )  # fmt: skip
        with self.connect() as db:
            db.executemany(
                """INSERT INTO equipment (id, make, model, serial, total_time, total_cycles, last_event)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET make=excluded.make, model=excluded.model,
                     serial=excluded.serial, last_event=excluded.last_event,
                     total_time=COALESCE(excluded.total_time, total_time),
                     total_cycles=COALESCE(excluded.total_cycles, total_cycles)
                   WHERE excluded.last_event >= COALESCE(equipment.last_event, '')""",
                [
                    (key, a["make"], a["model"], a["serial"], a["time"], a["cycles"], a["date"])
                    for key, a in fleet.items()
                ],
            )
            db.executemany("INSERT OR IGNORE INTO history VALUES (?,?,?,?,?,?,?,?,?,?)", events)
            db.executemany("INSERT OR IGNORE INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", tickets)
            db.execute(
                "UPDATE equipment SET reports = (SELECT COUNT(*) FROM history WHERE equipment_id = equipment.id)"
            )
        return {"equipements": len(fleet), "rapports": len(events), "tickets_ouverts": len(tickets)}

    # --- Lecture ----------------------------------------------------------------
    def equipment(self, equipment_id: str) -> dict[str, Any]:
        key = normalise_equipment_id(equipment_id)
        with self.connect() as db:
            row = db.execute("SELECT * FROM equipment WHERE id = ?", (key,)).fetchone()
        if row is None:
            raise UnknownEquipment(f"Équipement inconnu : {key}")
        return dict(row)

    def search_equipment(self, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        like = f"%{query.strip().upper()}%"
        with self.connect() as db:
            rows = db.execute(
                """SELECT e.*, (SELECT COUNT(*) FROM tickets t
                                WHERE t.equipment_id = e.id AND t.status <> 'clos') AS open_tickets
                   FROM equipment e WHERE e.id LIKE ? OR e.make LIKE ? OR e.model LIKE ?
                   ORDER BY e.reports DESC, e.id LIMIT ?""",
                (like, like, like, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def history(
        self, equipment_id: str, limit: int = 10, ata: str = "", keyword: str = ""
    ) -> dict[str, Any]:
        equipment = self.equipment(equipment_id)
        where, params = ["equipment_id = ?"], [equipment["id"]]
        if ata:
            where.append("ata LIKE ?")
            params.append(f"{ata}%")
        if keyword:
            where.append("(description LIKE ? OR part LIKE ? OR condition LIKE ?)")
            params += [f"%{keyword}%"] * 3
        clause = " AND ".join(where)
        with self.connect() as db:
            total = db.execute(f"SELECT COUNT(*) FROM history WHERE {clause}", params).fetchone()[0]
            rows = db.execute(
                f"SELECT * FROM history WHERE {clause} ORDER BY date DESC, id DESC LIMIT ?", [*params, limit]
            ).fetchall()
            chapters = db.execute(
                f"""SELECT substr(ata, 1, 2) AS chapter, COUNT(*) AS n FROM history WHERE {clause}
                    GROUP BY chapter ORDER BY n DESC LIMIT 6""",
                params,
            ).fetchall()
        return {
            "equipment": equipment,
            "total": total,
            "chapters": [{**dict(c), "name": chapter_name(c["chapter"])} for c in chapters],
            "events": [{**dict(r), "ata_name": chapter_name(r["ata"])} for r in rows],
        }

    def open_tickets(self, equipment_id: str = "", limit: int = 20) -> dict[str, Any]:
        where, params = "status <> 'clos'", []
        if equipment_id:
            where += " AND equipment_id = ?"
            params.append(self.equipment(equipment_id)["id"])
        with self.connect() as db:
            total = db.execute(f"SELECT COUNT(*) FROM tickets WHERE {where}", params).fetchone()[0]
            rows = db.execute(
                f"""SELECT * FROM tickets WHERE {where}
                    ORDER BY CASE priority WHEN 'critique' THEN 0 WHEN 'haute' THEN 1
                             WHEN 'normale' THEN 2 ELSE 3 END, created_at DESC LIMIT ?""",
                [*params, limit],
            ).fetchall()
        return {"total": total, "tickets": [dict(r) for r in rows]}

    def ticket(self, ticket_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            events = db.execute(
                "SELECT at, actor, event, detail FROM ticket_events WHERE ticket_id = ? ORDER BY id", (ticket_id,)
            ).fetchall()
        if row is None:
            raise LookupError(f"Ticket inconnu : {ticket_id}")
        return {**dict(row), "events": [dict(e) for e in events]}

    # --- Écriture ---------------------------------------------------------------
    def create_ticket(
        self, *, equipment_id: str, title: str, description: str, priority: str,
        idempotency_key: str, created_by: str, approved_by: str,
    ) -> dict[str, Any]:  # fmt: skip
        """Crée un ticket une seule fois par clé d'idempotence, même en cas d'appels simultanés."""
        if priority not in PRIORITIES:
            raise ValueError(f"Priorité inconnue : {priority}")
        if not title.strip() or not description.strip():
            raise ValueError("Le titre et la description sont obligatoires")
        if len(idempotency_key) < 8:
            raise ValueError("Clé d'idempotence absente ou trop courte")
        equipment = self.equipment(equipment_id)
        ticket_id = f"MD-{datetime.now(UTC):%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        with self.connect() as db:
            inserted = db.execute(
                """INSERT INTO tickets (id, equipment_id, title, description, priority, status, created_at,
                                        created_by, approved_by, source, idempotency_key)
                   VALUES (?,?,?,?,?,'ouvert',?,?,?,'MaintiDoc',?) ON CONFLICT(idempotency_key) DO NOTHING""",
                (ticket_id, equipment["id"], title.strip()[:140], description.strip()[:4000], priority, now(),
                 created_by, approved_by, idempotency_key),
            ).rowcount  # fmt: skip
            if inserted:
                db.execute(
                    "INSERT INTO ticket_events (ticket_id, at, actor, event, detail) VALUES (?,?,?,?,?)",
                    (ticket_id, now(), approved_by, "creation", f"préparé par {created_by}"),
                )
            row = db.execute("SELECT id FROM tickets WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        return {**self.ticket(row["id"]), "created": bool(inserted)}

    def stats(self) -> dict[str, int]:
        with self.connect() as db:
            count = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
            return {
                "equipements": count("SELECT COUNT(*) FROM equipment"),
                "rapports": count("SELECT COUNT(*) FROM history"),
                "tickets_ouverts": count("SELECT COUNT(*) FROM tickets WHERE status <> 'clos'"),
            }
