import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select

from ppsecurity.core import auth, db
from ppsecurity.devices import ptz


class UsuariosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "usuarios.db")

    def tearDown(self):
        auth.set_current(None)

    def test_senha_guardada_com_hash(self):
        stored = auth.hash_password("abc123")
        self.assertNotIn("abc123", stored)
        self.assertTrue(auth.check_password("abc123", stored))
        self.assertFalse(auth.check_password("abc124", stored))
        self.assertFalse(auth.check_password("abc123", "lixo"))

    def test_regras_de_senha(self):
        self.assertTrue(auth.password_problem("a1"))
        self.assertTrue(auth.password_problem("somenteletras"))
        self.assertTrue(auth.password_problem("12345678"))
        self.assertEqual(auth.password_problem("senha123"), "")

    def test_login_e_bloqueio(self):
        auth.create_user("Maria", "senha123", auth.ROLE_OPERATOR)
        user, reason = auth.login("maria", "errada1")
        self.assertIsNone(user)
        self.assertTrue(reason)
        user, _ = auth.login(" MARIA ", "senha123")
        self.assertIsNotNone(user)
        self.assertEqual(auth.current_name(), "maria")
        for _ in range(auth.MAX_ATTEMPTS):
            auth.login("maria", "errada1")
        user, reason = auth.login("maria", "senha123")
        self.assertIsNone(user, "deveria estar bloqueado depois de várias tentativas")
        self.assertIn("bloqueado", reason)
        actions = [a.action for a in db.session().scalars(select(db.AuditLog))]
        self.assertIn("Login", actions)
        self.assertIn("Login recusado", actions)

    def test_permissoes_por_funcao(self):
        self.assertEqual(auth.ROLES, [auth.ROLE_SUPERVISOR, auth.ROLE_OPERATOR])
        self.assertEqual(auth.ROLE_ADMIN, auth.ROLE_SUPERVISOR)  # nome antigo ainda funciona
        self.assertFalse(hasattr(auth, "ROLE_VIEWER"))
        operador = auth.create_user("joao", "senha123", auth.ROLE_OPERATOR)
        auth.set_current(operador)
        for key in ("home", "live", "playback", "events", "maps", "faces", "plates", "perimeter",
                    "counting", "search", "parking", "heatmap", "reports"):
            self.assertTrue(auth.can_open(key), key)
        for key in auth.SETTINGS_PAGES:  # tudo que fica dentro da Configuração
            self.assertFalse(auth.can_open(key), key)
        self.assertFalse(auth.can(auth.CAN_CONFIGURE))
        self.assertTrue(auth.can(auth.CAN_EDIT_REGISTRY))
        self.assertTrue(auth.can(auth.CAN_CREATE_FOLDERS))
        self.assertTrue(auth.can(auth.CAN_EXPORT))  # vê o botão; a exportação pede a supervisão
        chefe = auth.create_user("chefe", "senha123", auth.ROLE_ADMIN)
        auth.set_current(chefe)
        self.assertEqual(auth.current_role(), auth.ROLE_SUPERVISOR)
        for key in ("settings", "users", "devices", "recording", "live"):
            self.assertTrue(auth.can_open(key), key)
        self.assertTrue(auth.can(auth.CAN_CONFIGURE))
        self.assertTrue(auth.can(auth.CAN_EXPORT))

    def test_migracao_de_perfis(self):
        s = db.session()
        for name, old in (("adm_antigo", "Administrador"), ("op_antigo", "Operador"),
                          ("vis_antigo", "Visualizador")):
            s.add(db.User(username=name, password_hash=auth.hash_password("senha123"), role=old))
        s.commit()
        self.assertEqual(auth.migrate_roles(), 3)
        roles = {u.username: u.role for u in s.scalars(select(db.User))}
        self.assertEqual(roles["adm_antigo"], auth.ROLE_SUPERVISOR)
        self.assertEqual(roles["op_antigo"], auth.ROLE_OPERATOR)
        self.assertEqual(roles["vis_antigo"], auth.ROLE_OPERATOR)
        self.assertEqual(auth.migrate_roles(), 0)  # já migrado
        # Migração preguiçosa: também acontece ao entrar.
        s.add(db.User(username="tardio", password_hash=auth.hash_password("senha123"),
                      role="Administrador"))
        s.commit()
        user, _ = auth.login("Tardio", "senha123")
        self.assertIsNotNone(user)
        self.assertEqual(user.role, auth.ROLE_SUPERVISOR)
        self.assertEqual(auth.normalize_role("qualquer coisa"), auth.ROLE_OPERATOR)

    def test_alvo_ptz(self):
        nvr = db.Device(name="NVR", host="10.0.0.9", protocol=db.PROTO_INTELBRAS, onvif_port=8080,
                        username="admin")
        nvr.password = "x1"
        nvr.set_channel_count(4)
        cam = db.Device(name="Cam", host="10.0.0.10", protocol=db.PROTO_ONVIF, port=8899)
        cam.set_channel_count(1)
        test = db.Device(name="Teste", host="video.mp4", protocol=db.PROTO_FILE)
        test.set_channel_count(1)
        db.session().add_all([nvr, cam, test])
        db.session().commit()
        t = ptz.target_for_channel(nvr.channels[2])
        self.assertEqual((t.host, t.port, t.password, t.channel_index), ("10.0.0.9", 8080, "x1", 2))
        self.assertEqual(ptz.target_for_channel(cam.channels[0]).port, 8899)
        self.assertIsNone(ptz.target_for_channel(test.channels[0]))


if __name__ == "__main__":
    unittest.main()
