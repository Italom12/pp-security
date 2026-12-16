import tests.base  # noqa: F401  (precisa vir primeiro)

import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from ppsecurity.devices import nvr_encode

ENCODE = """table.Encode[0].MainFormat[0].Video.Width=2560
table.Encode[0].ExtraFormat[0].Video.BitRate=512
table.Encode[0].ExtraFormat[0].Video.Compression=H.264
table.Encode[0].ExtraFormat[0].Video.FPS=30
table.Encode[0].ExtraFormat[0].Video.Height=480
table.Encode[0].ExtraFormat[0].Video.Width=704
table.Encode[1].ExtraFormat[0].Video.FPS=15.000000
table.Encode[1].ExtraFormat[0].Video.Height=288
table.Encode[1].ExtraFormat[0].Video.Width=352
table.Encode[2].ExtraFormat[1].Video.Width=640
"""


class _NVR(BaseHTTPRequestHandler):
    calls: list[str] = []
    answer = "OK"

    def do_GET(self):
        _NVR.calls.append(self.path)
        body = ENCODE if "getConfig" in self.path else _NVR.answer
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class ImagemSecundariaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _NVR)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_le_a_imagem_secundaria_de_cada_canal(self):
        subs = nvr_encode.parse_substreams(ENCODE)
        self.assertEqual(subs, {1: nvr_encode.SubStream(704, 480, 30, 512),
                                2: nvr_encode.SubStream(352, 288, 15, 0)})
        self.assertEqual(subs[1].label, "704×480, 30 imagens/s")

    def test_pedido_de_mudanca(self):
        q = nvr_encode.set_query(5, nvr_encode.SubStream(352, 240, 10, 256))
        self.assertEqual(q, "Encode[4].ExtraFormat[0].Video.Width=352&"
                            "Encode[4].ExtraFormat[0].Video.Height=240&"
                            "Encode[4].ExtraFormat[0].Video.FPS=10&"
                            "Encode[4].ExtraFormat[0].Video.BitRate=256")

    def test_conversa_com_o_nvr(self):
        subs = nvr_encode.fetch_substreams("127.0.0.1", self.port, "admin", "x")
        self.assertEqual(sorted(subs), [1, 2])
        sub = nvr_encode.PRESETS["Leve (352×240, 10 imagens/s)"]
        _NVR.calls.clear()
        self.assertEqual(nvr_encode.apply_substream("127.0.0.1", self.port, "admin", "x", 3, sub), "")
        self.assertIn("action=setConfig&Encode[2].ExtraFormat[0].Video.Width=352", _NVR.calls[0])
        _NVR.answer = "Error\r\nBad Request!"
        try:
            self.assertEqual(nvr_encode.apply_substream("127.0.0.1", self.port, "a", "x", 3, sub),
                             "a câmera não aceitou essa resolução")
        finally:
            _NVR.answer = "OK"

    def test_aparelho_desligado(self):
        with self.assertRaises(ConnectionError):
            nvr_encode.fetch_substreams("127.0.0.1", 1, "a", "b", timeout=1)


if __name__ == "__main__":
    unittest.main()
