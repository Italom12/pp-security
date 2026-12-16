import tests.base  # noqa: F401  (pasta de dados temporária)

import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from ppsecurity import config
from ppsecurity.core import backup, db


def _close_db() -> None:
    """Fecha o banco (no programa a restauração roda antes do init_db)."""
    s = db.session()
    s.close()
    s.get_bind().dispose()


class BackupTest(unittest.TestCase):
    def setUp(self):
        db.init_db()  # usa config.DB_PATH, dentro da pasta temporária
        dev = db.Device(name="Câmera backup", host="10.0.0.9", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(2)
        db.session().add(dev)
        db.session().commit()
        config.FACES_DIR.mkdir(parents=True, exist_ok=True)
        (config.FACES_DIR / "pessoa_1.jpg").write_bytes(b"foto")
        self.out = Path(tempfile.mkdtemp(prefix="ppsec_bk_"))

    def tearDown(self):
        for d in db.all_devices():
            db.session().delete(d)
        db.session().commit()
        _close_db()  # cada init_db cria um engine novo; o antigo prenderia o arquivo

    def test_create_and_manifest(self):
        path = backup.create_backup(self.out)
        self.assertTrue(path.name.startswith("PPSecurity_backup_"))
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
        self.assertIn("ppsecurity.db", names)
        self.assertIn(f"{config.FACES_DIR.name}/pessoa_1.jpg", names)
        m = backup.read_manifest(path)
        self.assertEqual(m["contagens"]["dispositivos"], 1)
        self.assertEqual(m["contagens"]["canais"], 2)
        self.assertFalse(m["automatico"])
        no_photos = backup.create_backup(self.out, include_photos=False)
        with zipfile.ZipFile(no_photos) as z:
            self.assertFalse(any(n.startswith(config.FACES_DIR.name) for n in z.namelist()))

    def test_rejects_other_zip(self):
        bad = self.out / "outro.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("leia.txt", "nada")
        with self.assertRaises(ValueError):
            backup.read_manifest(bad)
        (self.out / "texto.zip").write_text("não é zip")
        with self.assertRaises(ValueError):
            backup.read_manifest(self.out / "texto.zip")
        with self.assertRaises(ValueError):
            backup.stage_restore(bad)
        self.assertFalse(backup.has_pending_restore())

    def test_restore_swaps_db_and_keeps_old(self):
        path = backup.create_backup(self.out)
        # Depois do backup: muda a configuração e as fotos.
        db.session().add(db.Device(name="Câmera nova", host="10.0.0.10",
                                   protocol=db.PROTO_INTELBRAS))
        db.session().commit()
        (config.FACES_DIR / "pessoa_1.jpg").write_bytes(b"foto nova")
        backup.stage_restore(path)
        self.assertTrue(backup.has_pending_restore())
        _close_db()
        self.assertTrue(backup.apply_pending_restore())
        self.assertFalse(backup.apply_pending_restore())  # nada mais em espera
        self.assertFalse(backup.pending_dir().exists())
        db.init_db()
        names = [d.name for d in db.all_devices()]
        self.assertEqual(names, ["Câmera backup"])
        self.assertEqual((config.FACES_DIR / "pessoa_1.jpg").read_bytes(), b"foto")
        kept = sorted(config.DATA_DIR.glob("antes_da_restauracao_*"))
        self.assertTrue(kept)
        old = kept[-1]
        self.assertTrue((old / config.DB_PATH.name).exists())
        self.assertEqual((old / config.FACES_DIR.name / "pessoa_1.jpg").read_bytes(), b"foto nova")

    def test_prune_keeps_newest_automatic(self):
        paths = []
        for _ in range(4):
            paths.append(backup.create_backup(self.out, include_photos=False, automatic=True))
            time.sleep(1.05)  # a data do manifesto tem resolução de segundos
        manual = backup.create_backup(self.out, include_photos=False)
        removed = backup.prune_backups(self.out, 2)
        self.assertEqual(sorted(removed), sorted(paths[:2]))
        left = {b["path"] for b in backup.list_backups(self.out)}
        self.assertEqual(left, {paths[2], paths[3], manual})

    def test_settings_defaults(self):
        self.assertEqual(backup.backup_hour(), 2)
        self.assertEqual(backup.backup_keep(), 14)
        self.assertEqual(backup.backup_dir(), config.DATA_DIR / "backups")


class BackupPageTest(unittest.TestCase):
    def test_page_builds(self):
        from PySide6.QtWidgets import QApplication
        from ppsecurity.ui.backup_page import BackupPage
        from ppsecurity.ui.widgets import AppState
        app = QApplication.instance() or QApplication([])
        db.init_db()
        sched = backup.BackupScheduler()
        page = BackupPage(AppState(), sched)
        page.resize(1200, 800)
        self.assertTrue(page.empty.isVisibleTo(page) or page.table.isVisibleTo(page))
        sched.stop()
        _close_db()
        del app


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    unittest.main()
