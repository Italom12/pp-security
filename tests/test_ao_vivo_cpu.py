"""CPU da tela ao vivo (campo 14/11/2026: i7-8700 em ~60% sem nenhuma IA ligada)."""
import unittest
from unittest import mock

from ppsecurity.devices.urls import guess_sub_url
from ppsecurity.video import stream


class FluxoSecundario(unittest.TestCase):
    def test_deduz_o_secundario_do_principal(self):
        casos = {
            "rtsp://u:s@10.0.0.2:554/cam/realmonitor?channel=3&subtype=0":
                "rtsp://u:s@10.0.0.2:554/cam/realmonitor?channel=3&subtype=1",
            "rtsp://10.0.0.2/Streaming/Channels/101": "rtsp://10.0.0.2/Streaming/Channels/102",
            "rtsp://10.0.0.2/Streaming/Channels/1201": "rtsp://10.0.0.2/Streaming/Channels/1202",
            "rtsp://10.0.0.2/h264/ch1/main/av_stream": "rtsp://10.0.0.2/h264/ch1/sub/av_stream",
        }
        for main, sub in casos.items():
            self.assertEqual(guess_sub_url(main), sub)
        for desconhecido in ("rtsp://10.0.0.2/live", "", "C:/videos/teste.mp4",
                             "rtsp://10.0.0.2/cam/realmonitor?channel=10&subtype=1"):
            self.assertEqual(guess_sub_url(desconhecido), "")


class LeitorCompartilhado(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(stream.StreamReader, "start")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(stream._shared.clear)

    def test_abas_com_a_mesma_camera_abrem_um_video_so(self):
        a = stream.acquire("rtsp://cam/1")
        b = stream.acquire("rtsp://cam/1")
        c = stream.acquire("rtsp://cam/2")
        self.assertIs(a, b)
        self.assertIsNot(a, c)
        a.set_viewer(1, False, 320, 6)   # aba escondida
        a.set_viewer(2, True, 960, 15)   # aba na tela
        self.assertTrue(a.display)
        self.assertEqual((a.target_width, a.display_fps), (960, 15))
        with mock.patch.object(stream.StreamReader, "retire") as retire:
            stream.release(a, 2)          # sobra só a aba escondida
            self.assertFalse(a.display)
            retire.assert_not_called()
            stream.release(a, 1)          # ninguém mais: fecha o vídeo
            retire.assert_called_once()
        self.assertIsNot(stream.acquire("rtsp://cam/1"), a)

    def test_todas_as_janelas_recebem_o_mesmo_quadro(self):
        r = stream.acquire("rtsp://cam/3")
        r._image, r._taken = "quadro", False
        self.assertEqual(r.take_frame(), "quadro")
        self.assertEqual(r.take_frame(), "quadro")  # a segunda janela não fica sem imagem


if __name__ == "__main__":
    unittest.main()
