import tests.base  # noqa: F401  (precisa vir primeiro)

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from ppsecurity.core import db
from ppsecurity.licensing import ed25519, license
from tools import gerar_licenca

MACHINE = "AAAAA-BBBBB-CCCCC-DDDDD"
# Par de chaves descartável, só para os testes (nunca a chave real do fornecedor).
SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)


def make(cameras=60, face=2, plate=2, perimeter=0, machine=MACHINE, lid=None) -> dict:
    return gerar_licenca.build("Cliente Teste", machine, cameras, face, plate, perimeter,
                               "pedido 1", SECRET, license_id=lid)


class Ed25519Test(unittest.TestCase):
    def test_rfc8032_vector_1(self):
        sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        pk = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertEqual(ed25519.public_key(sk), pk)
        self.assertEqual(ed25519.sign(sk, b""), sig)
        self.assertTrue(ed25519.verify(pk, b"", sig))
        self.assertFalse(ed25519.verify(pk, b"x", sig))

    def test_roundtrip(self):
        sk, pk = ed25519.generate_keypair()
        sig = ed25519.sign(sk, b"licenca")
        self.assertTrue(ed25519.verify(pk, b"licenca", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"licenca", sig))


class LicenseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        self._orig = (license.PUBLIC_KEY_HEX, license.current_machine)
        license.PUBLIC_KEY_HEX = PUBLIC.hex()
        license.current_machine = lambda: MACHINE
        license._cache = None
        shutil.rmtree(license.license_dir(), ignore_errors=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="ppsec_lic_"))
        self._clear_devices()

    def tearDown(self):
        license.PUBLIC_KEY_HEX, license.current_machine = self._orig
        license._cache = None
        shutil.rmtree(license.license_dir(), ignore_errors=True)
        self._clear_devices()

    @staticmethod
    def _clear_devices():
        s = db.session()
        for d in s.query(db.Device).all():
            s.delete(d)
        s.commit()

    def write(self, doc: dict, name="x.ppslic") -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_install_and_signature(self):
        lic = license.install(self.write(make(lid="L1")))
        self.assertEqual((lic.cameras, lic.face, lic.plate), (60, 2, 2))
        self.assertTrue(Path(lic.path).exists())
        self.assertEqual([x.id for x in license.installed()], ["L1"])
        with self.assertRaisesRegex(ValueError, "já está instalada"):
            license.install(self.write(make(lid="L1"), "y.ppslic"))

    def test_tampered_rejected(self):
        doc = make()
        doc["payload"]["cameras"] = 999
        with self.assertRaisesRegex(ValueError, "assinatura"):
            license.install(self.write(doc))
        with self.assertRaisesRegex(ValueError, "não é uma licença"):
            license.install(self.write({"foo": 1}))

    def test_wrong_machine_rejected(self):
        with self.assertRaisesRegex(ValueError, "outro computador"):
            license.install(self.write(make(machine="11111-22222-33333-44444")))
        # Mesmo copiado à mão para a pasta, não conta.
        folder = license.license_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "licenca_outra.ppslic").write_text(
            json.dumps(make(machine="11111-22222-33333-44444")), encoding="utf-8")
        self.assertEqual(license.installed(), [])

    def test_vendor_cli(self):
        key = self.tmp / "chave_teste.txt"
        key.write_text(SECRET.hex(), encoding="utf-8")
        out = self.tmp / "saida"
        with contextlib.redirect_stdout(io.StringIO()):
            gerar_licenca.main(["--cliente", "Loja Recife", "--codigo", MACHINE.lower(),
                                "--cameras", "60", "--facial", "2", "--placas", "2",
                                "--chave", str(key), "--saida", str(out)])
        files = list(out.glob("licenca_*.ppslic"))
        self.assertEqual(len(files), 1)
        lic = license.install(files[0])
        self.assertEqual((lic.customer, lic.cameras, lic.perimeter), ("Loja Recife", 60, 0))

    def test_demo_limits(self):
        self.assertEqual(license.limits(), license.Limits(4, 1, 1, 1, demo=True))

    def test_edicao_sem_licenca(self):
        from unittest import mock
        with mock.patch.object(license, "SEM_LICENCA", True):
            self.assertEqual(license.limits(), license.FREE)
            self.assertEqual(license.can_add_channels(500), (True, ""))
            self._channels(3)
            self.assertTrue(license.can_enable("face_enabled", None)[0])

    def test_additive_and_duplicates(self):
        license.install(self.write(make(lid="A"), "a.ppslic"))
        license.install(self.write(make(cameras=20, face=1, plate=0, perimeter=4, lid="B"),
                                   "b.ppslic"))
        # cópia do mesmo id com outro nome de arquivo conta uma vez só
        shutil.copy(license.license_dir() / "licenca_A.ppslic",
                    license.license_dir() / "licenca_A_copia.ppslic")
        self.assertEqual(license.limits(), license.Limits(80, 3, 2, 4, demo=False))

    def _channels(self, n: int) -> list[int]:
        dev = db.Device(name="NVR", host="10.0.0.1", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(n)
        db.session().add(dev)
        db.session().commit()
        return [c.id for c in dev.channels]

    def test_can_enable_limit(self):
        ids = self._channels(3)  # modo demonstração: 1 facial
        ok, _ = license.can_enable("face_enabled", ids[0])
        self.assertTrue(ok)
        db.session().get(db.Channel, ids[0]).face_enabled = True
        db.session().commit()
        self.assertTrue(license.can_enable("face_enabled", ids[0])[0])  # já ligado nele
        ok, msg = license.can_enable("face_enabled", ids[1])
        self.assertFalse(ok)
        self.assertIn("reconhecimento facial", msg)
        self.assertEqual(license.usage().face, 1)
        self.assertEqual(license.usage().cameras, 3)

        license.install(self.write(make(face=2, lid="F")))
        self.assertTrue(license.can_enable("face_enabled", ids[1])[0])
        db.session().get(db.Channel, ids[1]).face_enabled = True
        db.session().commit()
        ok, msg = license.can_enable("face_enabled", ids[2])
        self.assertFalse(ok)
        self.assertIn("2 câmeras com reconhecimento facial e as 2 já estão em uso", msg)
        ok, msg = license.can_enable("perimeter_enabled", ids[2])
        self.assertFalse(ok)  # licença sem perímetro
        self.assertIn("não inclui", msg)

    def test_can_add_channels(self):
        self._channels(3)
        self.assertTrue(license.can_add_channels(1)[0])
        ok, msg = license.can_add_channels(2)
        self.assertFalse(ok)
        self.assertIn("demonstração", msg)


if __name__ == "__main__":
    unittest.main()
