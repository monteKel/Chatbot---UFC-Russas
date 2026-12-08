import sqlite3
from datetime import datetime, timedelta, timezone

import db


def test_history_order_and_limit():
    for i in range(5):
        db.save_message(1, "user" if i % 2 == 0 else "model", f"m{i}")
    assert db.get_history(1, limit=3) == [("user", "m2"), ("model", "m3"), ("user", "m4")]


def test_delete_user_data_removes_only_that_student():
    for chat_id in (1, 2):
        db.set_course(chat_id, "Engenharia Civil")
        db.save_message(chat_id, "user", f"oi de {chat_id}")
        db.add_complementary_hours(chat_id, 4, "c", "Curso", 8, 8, "pdf", None, "x", course="Engenharia Civil")
    db.save_feedback("anônimo")
    db.delete_user_data(1)
    assert db.get_course(1) is None and db.get_history(1) == [] and db.list_complementary_hours(1) == []
    assert db._conn.execute("SELECT COUNT(*) FROM users WHERE chat_id = 1").fetchone()[0] == 0
    assert db.get_course(2) == "Engenharia Civil" and len(db.list_complementary_hours(2)) == 1
    assert db._conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1


def test_course_roundtrip():
    assert db.get_course(5) is None
    db.set_course(5, "Engenharia Civil")
    db.set_course(5, "Engenharia de Software")
    assert db.get_course(5) == "Engenharia de Software"


def test_hours_crud_and_ownership():
    db.add_complementary_hours(1, 4, "c", "Curso A", 8, 8, "pdf", "F1", "x", course="Engenharia Civil")
    db.add_complementary_hours(1, 4, "c", "Curso B", 4, 4, "pdf", "F2", "x", course="Engenharia Civil")
    db.add_complementary_hours(2, 4, "c", "Outro aluno", 10, 10, "pdf", "F3", "x", course="Engenharia Civil")
    entries = db.list_complementary_hours(1)
    assert [e[2] for e in entries] == ["Curso A", "Curso B"]
    assert db.hours_by_group(1) == {4: 12}
    other_id = db.list_complementary_hours(2)[0][0]
    assert db.delete_complementary_hours(1, other_id) is False   # can't delete someone else's
    assert db.delete_complementary_hours(1, entries[0][0]) is True
    assert db.hours_by_group(1) == {4: 4}


def test_feedback_is_anonymous():
    db.save_feedback("o bot é ótimo")
    rows = db._conn.execute("SELECT chat_id, content FROM feedback").fetchall()
    assert rows == [(0, "o bot é ótimo")]
    assert db._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_old_feedback_is_anonymized_on_startup():
    db._conn.execute("INSERT INTO feedback (chat_id, content, created_at) VALUES (5834858732, 'antigo', 'x')")
    db._conn.commit()
    db.init_db()
    assert db._conn.execute("SELECT chat_id FROM feedback").fetchall() == [(0,)]


def test_delete_inactive_users_removes_everything_for_old_users_only():
    db.save_message(1, "user", "antigo")
    db.add_complementary_hours(1, 4, None, "Curso", 8, 8, "texto", None, "x", course="Engenharia Civil")
    db.save_message(2, "user", "recente")
    old = (datetime.now(timezone.utc) - timedelta(days=2000)).isoformat()
    db._conn.execute("UPDATE users SET last_active_at = ? WHERE chat_id = 1", (old,))
    db._conn.commit()
    assert db.delete_inactive_users(5 * 365) == 1
    assert db.get_history(1) == [] and db.list_complementary_hours(1) == []
    assert db.get_history(2) == [("user", "recente")]


def test_migration_adds_new_columns_to_old_database(monkeypatch, tmp_path):
    old = sqlite3.connect(tmp_path / "old.db", check_same_thread=False)
    old.execute("CREATE TABLE users (chat_id INTEGER PRIMARY KEY, course TEXT, created_at TEXT NOT NULL)")
    old.execute("CREATE TABLE complementary_hours (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, "
                "activity_group INTEGER NOT NULL, activity_name TEXT NOT NULL, hours REAL NOT NULL, "
                "status TEXT NOT NULL, created_at TEXT NOT NULL)")
    old.execute("INSERT INTO complementary_hours (chat_id, activity_group, activity_name, hours, status, created_at) "
                "VALUES (1, 7, 'Legado', 24, 'x', 'agora')")
    old.commit()
    monkeypatch.setattr(db, "_conn", old)
    db.init_db()
    columns = {row[1] for row in old.execute("PRAGMA table_info(complementary_hours)")}
    assert {"activity_item", "certificate_hours", "source", "file_id", "explanation", "course"} <= columns
    assert "last_active_at" in {row[1] for row in old.execute("PRAGMA table_info(users)")}
    # Rows saved before the course column existed still count for the student's current course.
    assert db.hours_by_group(1, "Engenharia Civil") == {7: 24}


def test_summary_covers_older_messages_and_leaves_recent_ones_out():
    for i in range(7):
        db.save_message(1, "user" if i % 2 == 0 else "model", f"m{i}")
    assert db.get_summary(1) == (None, 0)
    pending = db.messages_to_summarize(1, keep_recent=4)
    assert [content for _, _, content in pending] == ["m0", "m1", "m2"]
    db.save_summary(1, "resumo", pending[-1][0])
    assert db.get_summary(1) == ("resumo", pending[-1][0])
    assert db.messages_to_summarize(1, keep_recent=4) == []
    db.save_message(1, "user", "m7")
    assert [content for _, _, content in db.messages_to_summarize(1, keep_recent=4)] == ["m3"]


def test_reset_deletes_the_summary_and_a_late_summary_is_not_saved():
    db.save_message(1, "user", "antes do reset")
    old_id = db.messages_to_summarize(1, keep_recent=0)[-1][0]
    db.save_summary(1, "resumo antigo", old_id)
    db.delete_user_data(1)
    assert db.get_summary(1) == (None, 0)
    db.save_message(1, "user", "conversa nova")
    db.save_summary(1, "resumo antigo", old_id)          # was being generated while the student ran /reset
    assert db.get_summary(1) == (None, 0)
