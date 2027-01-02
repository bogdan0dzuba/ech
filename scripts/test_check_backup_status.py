"""Тесты scripts/check_backup_status.py: python3 -I -m unittest discover -s scripts -p 'test_check_backup_status.py'"""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_backup_status as C  # noqa: E402

NOW = 1_765_500_000  # любая фиксированная отметка


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def status(drill=None, last=NOW - 3600, remote=NOW - 3600, restore="2026-12-09T14:56:00Z selftest=ok tables=2 rows=5000 (для текущего ключа: да)",
           key="2026-12-09T14:58:00Z key=confirmed (для текущего ключа: да)", timer="active"):
    def row(name, v):
        return f"{name}: {v}" if v is not None else f"{name}: нет"
    return "\n".join([
        "== служба", "echo-api: active=inactive enabled=disabled флаг-запуска=нет",
        "== копии",
        row("last-ok", None if last is None else f"{last} db=db-x.dump.age files=files-x.tar.age"),
        row("remote-ok", remote), row("restore-verified", restore), row("key-confirmed", key),
        *(drill or []),
        f"timer: {timer}",
        "== релиз и окружение python", "текущий релиз: нет"])


def drill_lines(key="да", ok=None, fail=None):
    out = [f"drill-key: {key}"]
    out.append(f"drill-ok: {iso(ok)} db=db-x files=files-x tables=39 live=39 rows=5 members=3 tokens=прочитаны" if ok else "drill-ok: нет")
    out.append(f"drill-fail: {iso(fail)} этап=tokens код=1" if fail else "drill-fail: нет")
    return out


class Check(unittest.TestCase):
    def test_set_and_manifest_sum_are_reported(self):
        # Issue #410: метка и сумма попадают в журнал backup-watch (он печатает только эту оценку), код от них не зависит
        h, tail = "ab" * 32, "files=files-x.tar.age"
        code, msgs = C.evaluate(status().replace(tail, f"{tail} set=20260101T023000Z manifest_sha256={h}"), NOW)
        self.assertEqual(code, 0, msgs)
        self.assertIn(f"след: последний комплект 20260101T023000Z, manifest_sha256={h}", msgs)
        for bad in ("", f" set=20260101T023000Z manifest_sha256={h[:-1]}", f" set=x manifest_sha256={h}"):
            code, msgs = C.evaluate(status().replace(tail, tail + bad), NOW)
            self.assertEqual(code, 0, msgs)
            self.assertFalse([m for m in msgs if m.startswith("след:")], bad)
            self.assertTrue([m for m in msgs if "внешнего следа" in m], bad)

    def test_all_good(self):
        code, msgs = C.evaluate(status(), NOW)
        self.assertEqual(code, 0, msgs)

    def guard(self, at=NOW - 300, still=0, unsent=0, chat=NOW - 300, last=None):
        lines = last or f"last-pass: {at}\nopen: {still}\nunsent: {unsent}\nchannel-ok: {chat}"
        code, msgs = C.evaluate(status() + "\n== сторож\n" + lines + "\n== дальше\nunsent: 9", NOW)
        return code, [m for m in msgs if "сторож" in m]

    def test_room_thresholds_do_not_turn_red(self):
        def room(body):
            code, msgs = C.evaluate(status() + "\n== запас\n" + body + "\n== дальше\ndb-mb: 9999", NOW)
            self.assertEqual(code, 0, msgs)
            return msgs[-3:]
        self.assertEqual(room("db-mb: 999\npictures-mb: 499\nconnections: 69\nconnections-max: 100"),
                         ["ok: база, МБ: 999, порог 1000", "ok: картинки в базе, МБ: 499, порог 500", "ok: соединения базы: 69, порог 70"])
        self.assertEqual(room("db-mb: 1000\npictures-mb: 500\nconnections: 70"),
                         ["ПОРОГ: база, МБ: 1000, порог 1000", "ПОРОГ: картинки в базе, МБ: 500, порог 500", "ПОРОГ: соединения базы: 70, порог 70"])
        self.assertFalse([m for m in room("db-mb: нет") if not m.endswith("нет данных")])
        self.assertIn("заметка: на сервере echo-ctl без раздела «запас»", C.evaluate(status(), NOW)[1])

    def test_guard_in_order(self):
        self.assertEqual(self.guard(), (0, ["ok: сторож сервера: проход 5 мин назад"]))
        self.assertEqual(self.guard(at=NOW - 45 * 60, chat=NOW - 3 * 3600)[0], 0)  # ровно на пределе

    def test_silent_guard_is_a_failure(self):
        for kw, word in (({"at": NOW - 45 * 60 - 1}, "молчит"), ({"at": NOW + 601}, "из будущего"),
                         ({"last": "last-pass: нет"}, "записи о проходе нет"),
                         ({"last": f"last-pass: {NOW}\nopen: 0"}, "не разобран")):
            code, msgs = self.guard(**kw)
            self.assertEqual(code, 1, msgs)
            self.assertEqual(len(msgs), 1, msgs)
            self.assertIn(word, msgs[0])

    def test_guard_not_heard_is_a_failure(self):
        for kw, word in (({"unsent": 2}, "не ушло сообщений в Telegram: 2"), ({"chat": 0}, "ни разу не подтвердил"),
                         ({"chat": NOW - 3 * 3600 - 1}, "не подтверждает")):
            code, msgs = self.guard(**kw)
            self.assertEqual(code, 1, msgs)
            self.assertIn(word, msgs[-1])

    def test_guard_turned_off_on_purpose_is_a_note(self):
        code, msgs = self.guard(last=f"last-pass: {NOW - 90000}\nopen: 0\nunsent: 0\nchannel-ok: 0\ntimer: disabled")
        self.assertEqual(code, 0, msgs)
        self.assertTrue(len(msgs) == 1 and msgs[0].startswith("заметка: сторож сервера выключен намеренно"), msgs)
        self.assertEqual(self.guard(last=f"last-pass: {NOW - 90000}\ntimer: enabled")[0], 1)

    def test_open_trouble_already_told_is_not_a_failure(self):
        code, msgs = self.guard(still=3)
        self.assertEqual(code, 0, msgs)
        self.assertIn("держится бед: 3", msgs[-1])

    def test_old_server_without_guard_section(self):
        code, msgs = C.evaluate(status(), NOW)
        self.assertEqual(code, 0, msgs)
        self.assertTrue([m for m in msgs if m.startswith("заметка: ") and "сторож" in m])

    def test_no_section_is_no_data_not_ok(self):
        self.assertEqual(C.evaluate("", NOW)[0], 2)
        self.assertEqual(C.evaluate("== служба\necho-api: active=active\n", NOW)[0], 2)

    def test_stale_last_ok(self):
        code, msgs = C.evaluate(status(last=NOW - 9 * 3600), NOW)
        self.assertEqual(code, 1)
        self.assertTrue(any("старше 8" in m for m in msgs))

    def test_stale_remote_ok(self):
        self.assertEqual(C.evaluate(status(remote=NOW - 9 * 3600), NOW)[0], 1)

    def test_boundary_8h_still_ok(self):
        self.assertEqual(C.evaluate(status(last=NOW - 8 * 3600, remote=NOW - 8 * 3600), NOW)[0], 0)

    def test_missing_marks(self):
        for kw in ({"last": None}, {"remote": None}, {"restore": None}, {"key": None}):
            self.assertEqual(C.evaluate(status(**kw), NOW)[0], 1, kw)

    def test_timer_not_active(self):
        for t in ("inactive", "failed", "unknown", ""):
            self.assertEqual(C.evaluate(status(timer=t), NOW)[0], 1, t)

    def test_future_timestamp_rejected(self):
        self.assertEqual(C.evaluate(status(remote=NOW + 7200), NOW)[0], 1)

    def test_garbage_values_rejected(self):
        self.assertEqual(C.evaluate(status(last=None).replace("last-ok: нет", "last-ok: abc"), NOW)[0], 1)
        self.assertEqual(C.evaluate(status(restore="вчера"), NOW)[0], 1)

    def test_old_key_marks_fail_and_missing_suffix_is_no_data(self):
        # новый echo-ctl: «(для текущего ключа: нет)» = сбой; сервер со старым echo-ctl суффикса не печатает: нет данных (2)
        r = "2026-12-09T14:56:00Z selftest=ok tables=2 rows=5000"
        k = "2026-12-09T14:58:00Z key=confirmed"
        self.assertEqual(C.evaluate(status(restore=r + " (для текущего ключа: да)", key=k + " (для текущего ключа: да)"), NOW)[0], 0)
        # без признака (старый echo-ctl): закрыто по умолчанию, нет данных (2), не успех
        self.assertEqual(C.evaluate(status(restore=r, key=k), NOW)[0], 2)
        self.assertEqual(C.evaluate(status(restore=r + " (для текущего ключа: нет)"), NOW)[0], 1)
        self.assertEqual(C.evaluate(status(key=k + " (для текущего ключа: нет)"), NOW)[0], 1)

    def test_protect_is_note_not_failure(self):
        base = status()
        for extra, expect in (("", "не проверялась"), ("protect: 2026-12-11T10:00:00Z level=none versioning=off lock=off", "полной защиты"),
                              ("protect: 2026-12-11T10:00:00Z level=partial versioning=off lock=Enabled_режим=нет_дней=0_лет=0", "уровень: частичная"),
                              ("protect: 2026-12-11T10:00:00Z level=partial versioning=Enabled lock=Enabled_режим=GOVERNANCE_дней=30_лет=0", "уровень: частичная"),
                              ("protect: 2026-12-11T10:00:00Z versioning=Enabled lock=Enabled_режим=COMPLIANCE", "уровень: нет данных"),
                              ("protect: 2026-12-11T10:00:00Z level=full versioning=off lock=Enabled_режим=COMPLIANCE_дней=30_лет=0", "COMPLIANCE со сроком")):
            txt = base.replace("timer: active", extra + "\ntimer: active")
            code, msgs = C.evaluate(txt, NOW)
            self.assertEqual(code, 0, msgs)
            self.assertTrue(any(expect in m for m in msgs), (extra, msgs))

    def test_other_sections_do_not_leak_in(self):
        # строка remote-ok вне раздела «копии» не считается
        txt = status(remote=None) + "\nremote-ok: %d\n" % (NOW - 10)
        self.assertEqual(C.evaluate(txt, NOW)[0], 1)


class Drill(unittest.TestCase):
    def test_off_is_note_not_failure(self):
        code, msgs = C.evaluate(status(drill_lines("нет")), NOW)
        self.assertEqual(code, 0, msgs)
        self.assertTrue(any("не включена" in m for m in msgs))

    def test_old_server_without_drill_key_is_note(self):
        code, msgs = C.evaluate(status(), NOW)
        self.assertEqual(code, 0, msgs)
        self.assertTrue(any("нет данных о проверке восстановления" in m for m in msgs))

    def test_enabled_and_fresh_is_ok(self):
        code, msgs = C.evaluate(status(drill_lines(ok=NOW - 3 * 86400)), NOW)
        self.assertEqual(code, 0, msgs)
        self.assertTrue(any("ok: проверка восстановления боевой копии" in m for m in msgs))

    def test_enabled_but_never_passed_fails(self):
        self.assertEqual(C.evaluate(status(drill_lines()), NOW)[0], 1)

    def test_stale_fails_boundary_ok(self):
        self.assertEqual(C.evaluate(status(drill_lines(ok=NOW - 9 * 86400)), NOW)[0], 0)
        self.assertEqual(C.evaluate(status(drill_lines(ok=NOW - 10 * 86400)), NOW)[0], 1)

    def test_newer_fail_beats_older_ok(self):
        self.assertEqual(C.evaluate(status(drill_lines(ok=NOW - 5 * 86400, fail=NOW - 86400)), NOW)[0], 1)

    def test_older_fail_does_not_mask_newer_ok(self):
        self.assertEqual(C.evaluate(status(drill_lines(ok=NOW - 86400, fail=NOW - 5 * 86400)), NOW)[0], 0)

    def test_future_mark_rejected(self):
        self.assertEqual(C.evaluate(status(drill_lines(ok=NOW + 86400)), NOW)[0], 1)

    def test_garbage_ok_mark_is_missing(self):
        lines = ["drill-key: да", "drill-ok: когда-то", "drill-fail: нет"]
        self.assertEqual(C.evaluate(status(lines), NOW)[0], 1)

    def test_key_and_setting_mismatch_fails_even_with_old_ok(self):
        lines = ["drill-key: рассогласован", f"drill-ok: {iso(NOW - 43 * 86400)} db=x", "drill-fail: нет"]
        code, msgs = C.evaluate(status(lines), NOW)
        self.assertEqual(code, 1, msgs)

    def test_leftover_drill_db_fails(self):
        lines = drill_lines(ok=NOW - 86400) + ["drill-db: есть"]
        self.assertEqual(C.evaluate(status(lines), NOW)[0], 1)
        lines = drill_lines(ok=NOW - 86400) + ["drill-db: нет"]
        self.assertEqual(C.evaluate(status(lines), NOW)[0], 0)


if __name__ == "__main__":
    unittest.main()
