"""Processos fora do modo de economia do Windows: este e os filhos; e nada quebra onde não há esse modo."""
import subprocess
import sys
import time
import unittest
from unittest import mock

import psutil
from django.test import SimpleTestCase

from judhub import desempenho

FILHO = "import sys; sys.stdin.read()"


def _economia(pid=None):
    """(controlado pelo programa, economia ligada) de um processo, perguntando ao Windows."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = k.GetCurrentProcess.restype = wintypes.HANDLE
    k.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.OpenProcess(0x1000, False, pid) if pid else k.GetCurrentProcess()
    e = (wintypes.ULONG * 3)(1, 0, 0)
    try:
        assert k.GetProcessInformation(h, 4, ctypes.byref(e), ctypes.sizeof(e))
    finally:
        if pid:
            k.CloseHandle(h)
    return e[1], e[2]


class DesempenhoTest(SimpleTestCase):
    @unittest.skipUnless(sys.platform == "win32", "só no Windows")
    def test_este_processo_e_o_filho(self):
        self.assertTrue(desempenho.velocidade_normal())
        self.assertEqual(_economia(), (1, 0))
        with desempenho.FilhosEmVelocidadeNormal(intervalo_s=0.05):
            p = subprocess.Popen([sys.executable, "-c", FILHO], stdin=subprocess.PIPE)
            try:
                fim = time.monotonic() + 10
                while _economia(p.pid) != (1, 0) and time.monotonic() < fim:
                    time.sleep(0.05)
                self.assertEqual(_economia(p.pid), (1, 0))
                # no .venv, python.exe só abre o Python de verdade: quem faz a conta é o neto
                for neto in psutil.Process(p.pid).children():
                    while _economia(neto.pid) != (1, 0) and time.monotonic() < fim:
                        time.sleep(0.05)
                    self.assertEqual(_economia(neto.pid), (1, 0))
            finally:
                p.communicate(b"")

    def test_erro_dentro_do_with_sobe_e_a_vigia_para(self):
        v = desempenho.FilhosEmVelocidadeNormal(intervalo_s=0.05)
        with self.assertRaises(ValueError), v:
            raise ValueError("x")
        self.assertTrue(v.parar.is_set())
        self.assertFalse(v.fio and v.fio.is_alive())

    def test_falha_da_vigia_nao_chega_a_rodada(self):
        with mock.patch.object(desempenho.sys, "platform", "win32"):
            with mock.patch.object(desempenho.threading.Thread, "start", side_effect=RuntimeError("sem memória")):
                with desempenho.FilhosEmVelocidadeNormal() as v:
                    self.assertIsNone(v.fio)
            with mock.patch("psutil.Process", side_effect=OSError("x")) as p, desempenho.FilhosEmVelocidadeNormal(intervalo_s=0.02) as v:
                fim = time.monotonic() + 5
                while p.call_count < 3 and time.monotonic() < fim:
                    time.sleep(0.02)
                self.assertGreaterEqual(p.call_count, 3)  # continuou tentando
                self.assertTrue(v.fio.is_alive())

    def test_fora_do_windows_nao_faz_nada(self):
        with mock.patch.object(desempenho.sys, "platform", "linux"):
            self.assertFalse(desempenho.velocidade_normal())
            with desempenho.FilhosEmVelocidadeNormal() as v:
                self.assertIsNone(v.fio)
