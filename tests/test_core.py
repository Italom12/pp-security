import tests.base  # noqa: F401  (precisa vir primeiro)

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook

from ppsecurity.core import db
from ppsecurity.core.secrets import protect, unprotect
from ppsecurity.devices.importer import read_devices
from ppsecurity.devices.urls import safe_display, stream_source, with_credentials
from ppsecurity.recording import storage


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "teste.db")

    def test_senha_ida_e_volta(self):
        cifrada = protect("S3nh@:com/simbolos")
        self.assertNotIn("S3nh@", cifrada)
        self.assertEqual(unprotect(cifrada), "S3nh@:com/simbolos")
        self.assertEqual(unprotect("dpapi:%%%invalido"), "")

    def test_organizacao_por_caminho(self):
        org = db.organization_by_path("Raiz/Loja 1/Estoque")
        db.session().commit()
        self.assertEqual(org.path(), "Raiz / Loja 1 / Estoque")
        self.assertIs(db.organization_by_path("loja 1 > estoque"), org)

    def test_url_intelbras(self):
        dev = db.Device(name="NVR", host="10.0.0.5", protocol=db.PROTO_INTELBRAS,
                        rtsp_port=554, username="admin")
        dev.password = "a@b:c"
        dev.set_channel_count(3)
        db.session().add(dev)
        db.session().commit()
        ch = dev.channels[1]
        url = stream_source(ch, sub=True)
        self.assertEqual(url, "rtsp://admin:a%40b%3Ac@10.0.0.5:554/cam/realmonitor?channel=2&subtype=1")
        self.assertNotIn("a%40b", safe_display(url))
        dev.set_channel_count(1)
        db.session().commit()
        self.assertEqual(len(dev.channels), 1)

    def test_credenciais_nao_duplicam(self):
        self.assertEqual(with_credentials("rtsp://u:p@h/x", "a", "b"), "rtsp://u:p@h/x")

    def test_importar_planilha(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["Modelo de importação"])
        ws.append(["Categoria*", "Tipo*", "Protocolo*", "Modo de adição*", "Nome",
                   "Endereço IP/Domínio/ID registro/NS*", "Porta*", "Organização",
                   "IP do servidor", "Nome de usuário*", "Senha*", "Rede de trabalho*"])
        ws.append(["Encoder", "NVR", "Intelbras", "Endereço IP", "NVR Portaria",
                   "10.134.104.50", 37777, "Raiz/Portaria", "", "admin", "", "LAN"])
        ws.append(["Encoder", "IPC", "ONVIF", "Endereço IP", "", "10.1.1.9", 80, "", "", "admin", "x", "LAN"])
        path = self.tmp / "planilha.xlsx"
        wb.save(path)
        recs = read_devices(path)
        self.assertEqual(len(recs), 2)
        nvr, cam = recs
        self.assertEqual((nvr.name, nvr.host, nvr.port, nvr.kind), ("NVR Portaria", "10.134.104.50", 37777, "NVR"))
        self.assertEqual(nvr.username, "admin")
        self.assertEqual(nvr.channels, 16)
        self.assertTrue(any("senha" in w.lower() for w in nvr.warnings))
        self.assertEqual(cam.protocol, db.PROTO_ONVIF)
        self.assertEqual(cam.name, "10.1.1.9")

    def test_configuracoes(self):
        db.set_setting("retention_days", 15)
        self.assertEqual(db.get_setting("retention_days"), "15")
        self.assertEqual(db.get_setting("nao_existe", "padrao"), "padrao")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.folder = storage.channel_dir(self.root, 7)
        self.folder.mkdir(parents=True)
        # Três trechos de 5 min, há 3 dias, atravessando a meia-noite.
        self.base = (datetime.now() - timedelta(days=3)).replace(
            hour=23, minute=55, second=0, microsecond=0)
        for i in range(3):
            start = self.base + timedelta(minutes=5 * i)
            p = self.folder / f"{start:%Y%m%d_%H%M%S}.mkv"
            p.write_bytes(b"x")
            end_ts = (start + timedelta(minutes=5)).timestamp()
            os.utime(p, (end_ts, end_ts))

    def test_indice_e_localizacao(self):
        segs = storage.list_segments(self.root, 7)
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[0].seconds, 300)
        next_day = (self.base + timedelta(days=1)).date()
        self.assertEqual(len(storage.list_segments(self.root, 7, next_day)), 2)
        midnight = datetime.combine(next_day, datetime.min.time())
        idx, off = storage.locate(segs, midnight + timedelta(minutes=2, seconds=30))
        self.assertEqual((idx, off), (1, 150.0))
        self.assertIsNone(storage.locate(segs, midnight + timedelta(days=1)))
        dias = storage.days_with_recordings(self.root, 7)
        self.assertEqual(len(dias), 2)

    def test_limpeza_por_prazo(self):
        apagados = storage.cleanup(self.root, retention_days=1, min_free_gb=0)
        self.assertEqual(apagados, 3)  # todos são de mais de 1 dia atrás


if __name__ == "__main__":
    unittest.main()
