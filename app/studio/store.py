"""One worker. Immutable visual versions, scoped idempotency, persistent render jobs."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.brief.repository import Conflict, NotFound


def digest(*values):
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _finish_key(finish):
    # Picking the same products in a different order does not change a look.
    # Keep the original order in storage, including for previously rendered photos.
    return json.dumps({**finish, "products": sorted(finish.get("products", []))}, sort_keys=True)


def _looks(db, rid):
    unique, revisions = {}, {}
    for row in db.execute("SELECT * FROM looks WHERE room=? ORDER BY revision", (rid,)):
        finish = json.loads(row["finish"])
        revision = row["revision"]
        # Older clients saved copies both on restore and on reselecting a product.
        # All existing revision numbers still resolve to the first matching look.
        revisions[str(revision)] = unique.setdefault(
            _finish_key(finish), dict(revision=revision, note=row["note"], finish=finish)
        )
    return unique, revisions


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS deliveries(
                  room TEXT PRIMARY KEY, dates TEXT NOT NULL, forecast_run TEXT, options TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS comparisons(
                  room TEXT, revision INTEGER, snapshot TEXT, PRIMARY KEY(room,revision));
                CREATE TABLE IF NOT EXISTS rooms(
                  id TEXT PRIMARY KEY, owner TEXT, name TEXT, kind TEXT, project TEXT UNIQUE,
                  version INTEGER, apartment TEXT);
                CREATE TABLE IF NOT EXISTS looks(
                  room TEXT, revision INTEGER, finish TEXT, note TEXT,
                  PRIMARY KEY(room,revision));
                CREATE TABLE IF NOT EXISTS selected_looks(
                  room TEXT PRIMARY KEY, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS commands(
                  owner TEXT, action TEXT, hash TEXT, room TEXT, PRIMARY KEY(owner,action));
                CREATE TABLE IF NOT EXISTS renders(
                  id TEXT PRIMARY KEY, room TEXT, revision INTEGER, state TEXT, error TEXT);
                CREATE TABLE IF NOT EXISTS render_choices(
                  image TEXT PRIMARY KEY, scene TEXT NOT NULL, selected_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS renders_by_room ON renders(room);
                UPDATE renders SET state='interrupted', error='Перезапуск сервера. Повторите вручную.'
                  WHERE state='pending';
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def room(self, owner, rid):
        with self.db() as db:
            row = db.execute("SELECT * FROM rooms WHERE owner=? AND id=?", (owner, rid)).fetchone()
        if not row:
            raise NotFound("Комната не найдена")
        return dict(row)

    def rooms(self, owner):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM rooms WHERE owner=? ORDER BY rowid DESC", (owner,)
                )
            ]

    def previous(self, owner, action, fingerprint):
        with self.db() as db:
            record = db.execute(
                "SELECT hash,room FROM commands WHERE owner=? AND action=?", (owner, action)
            ).fetchone()
            if record and record["hash"] != fingerprint:
                raise Conflict("Повтор действия с другими параметрами")
            return record["room"] if record else None

    def create(self, owner, rid, room, pid, action, fingerprint, finish):
        with self.db() as db:
            db.execute(
                "INSERT INTO rooms VALUES(?,?,?,?,?,1,'default')",
                (rid, owner, room.name, room.kind, pid),
            )
            db.execute(
                "INSERT INTO looks VALUES(?,1,?,?)", (rid, json.dumps(finish), "Исходный интерьер")
            )
            db.execute("INSERT INTO commands VALUES(?,?,?,?)", (owner, action, fingerprint, rid))

    def apply(
        self,
        room,
        action,
        fingerprint,
        finish=None,
        note=None,
        render=None,
        before=None,
        delivery=None,
        select_revision=None,
        render_choice=None,
    ):
        with self.db() as db:
            updated = db.execute(
                "UPDATE rooms SET version=version+1 WHERE id=? AND version=?",
                (room["id"], room["version"]),
            )
            if not updated.rowcount:
                raise Conflict("Комната уже изменилась")
            if delivery:
                dates, run, options = delivery
                db.execute(
                    "INSERT OR REPLACE INTO deliveries VALUES(?,?,?,?)",
                    (room["id"], json.dumps(dates), run, json.dumps(options)),
                )
            if before:
                db.execute(
                    "INSERT INTO comparisons VALUES(?,?,?)",
                    (room["id"], room["version"], json.dumps(before, ensure_ascii=False)),
                )
            if finish is not None:
                unique, _ = _looks(db, room["id"])
                match = unique.get(_finish_key(finish))
                if match is not None:
                    select_revision = match["revision"]
            if select_revision is not None:
                db.execute(
                    "INSERT OR REPLACE INTO selected_looks(room,revision) VALUES(?,?)",
                    (room["id"], select_revision),
                )
            elif finish is not None:
                db.execute(
                    "INSERT INTO looks VALUES(?,?,?,?)",
                    (room["id"], room["version"] + 1, json.dumps(finish), note),
                )
                db.execute("DELETE FROM selected_looks WHERE room=?", (room["id"],))
            if render:
                db.execute(
                    "INSERT OR REPLACE INTO renders VALUES(?,?,?,'pending',NULL)",
                    (render, room["id"], room["version"] + 1),
                )
            if render_choice:
                scene, image = render_choice
                db.execute(
                    "INSERT OR REPLACE INTO render_choices VALUES(?,?,?)",
                    (image, scene, room["version"] + 1),
                )
            db.execute(
                "INSERT INTO commands VALUES(?,?,?,?)",
                (room["owner"], action, fingerprint, room["id"]),
            )

    def history(self, rid, revision=None):
        """Return the selected or requested look and the distinct looks, newest first."""
        with self.db() as db:
            unique, revisions = _looks(db, rid)
            if revision is None:
                selected = db.execute(
                    "SELECT revision FROM selected_looks WHERE room=?", (rid,)
                ).fetchone()
                revision = selected["revision"] if selected else next(reversed(revisions))
        if str(revision) not in revisions:
            raise ValueError("Версия не найдена")
        return revisions[str(revision)], list(reversed(unique.values()))

    def finish(self, rid, revision):
        with self.db() as db:
            row = db.execute(
                "SELECT finish FROM looks WHERE room=? AND revision=?", (rid, revision)
            ).fetchone()
        if not row:
            raise ValueError("Версия не найдена")
        return json.loads(row["finish"])

    def scene_jobs(self, rid, scene):
        """Old rows use the scene key itself. Keep generation and selection order separate."""
        with self.db() as db:
            rows = db.execute(
                """SELECT r.* FROM renders r LEFT JOIN render_choices c ON c.image=r.id
                   WHERE r.room=? AND (r.id=? OR c.scene=?)
                   ORDER BY coalesce(c.selected_at,r.revision) DESC""",
                (rid, scene, scene),
            ).fetchall()
        return [dict(row, has_reference=row["id"] != scene) for row in rows]

    def job(self, rid, key=None):
        with self.db() as db:
            row = (
                db.execute("SELECT * FROM renders WHERE room=? AND id=?", (rid, key)).fetchone()
                if key
                else (
                    db.execute(
                        """SELECT r.* FROM renders r LEFT JOIN render_choices c ON c.image=r.id
                           WHERE r.room=? AND r.state='ready'
                           ORDER BY coalesce(c.selected_at,r.revision) DESC LIMIT 1""",
                        (rid,),
                    ).fetchone()
                )
            )
        return dict(row) if row else None

    def finish_job(self, key, status, message=None):
        with self.db() as db:
            db.execute("UPDATE renders SET state=?,error=? WHERE id=?", (status, message, key))

    def deliveries(self, rid, run):
        with self.db() as db:
            row = db.execute("SELECT * FROM deliveries WHERE room=?", (rid,)).fetchone()
        if not row:
            return {}, []
        return json.loads(row["dates"]), json.loads(row["options"]) if run == row[
            "forecast_run"
        ] else []

    def comparisons(self, rid):
        with self.db() as db:
            return [
                json.loads(r["snapshot"])
                for r in db.execute(
                    "SELECT snapshot FROM comparisons WHERE room=? ORDER BY revision DESC LIMIT 20",
                    (rid,),
                )
            ]
