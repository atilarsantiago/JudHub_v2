"""Tira os processos do FarolJud do modo de economia do Windows.

O Windows 11 passa para o modo eficiência (EcoQoS) os programas que rodam sem janela: medido em 18/12/2026, o motor leva até 3
vezes o tempo, e a atualização do painel ia de 8 a 10 para 19 minutos, conforme o Windows aplicasse isso ou não. Cada processo pode dizer
que não quer. Não muda prioridade, energia da máquina nem conta nenhuma: só a velocidade. Os processos filhos não herdam."""
import sys
import threading


def _liberar(pid=None):
    """Um processo (este, sem pid) fora do modo de economia. Devolve se conseguiu; nunca levanta erro."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class Estado(ctypes.Structure):
            _fields_ = [("versao", wintypes.ULONG), ("controla", wintypes.ULONG), ("ligado", wintypes.ULONG)]
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = k.GetCurrentProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        h = k.OpenProcess(0x0200, False, pid) if pid else k.GetCurrentProcess()  # PROCESS_SET_INFORMATION
        if not h:
            return False
        try:
            e = Estado(1, 1, 0)  # controlar a velocidade de execução: economia desligada
            return bool(k.SetProcessInformation(h, 4, ctypes.byref(e), ctypes.sizeof(e)))  # 4 = ProcessPowerThrottling
        finally:
            if pid:
                k.CloseHandle(h)
    except Exception:  # Windows antigo ou sem permissão: segue na velocidade que o Windows der
        return False


def velocidade_normal():
    return _liberar()


class FilhosEmVelocidadeNormal:
    """with: enquanto durar, os processos filhos (e os filhos deles) também saem do modo de economia ao aparecer."""

    def __init__(self, intervalo_s=2):  # cada olhada lista os processos da máquina (uns 0,1 s de processador)
        self.intervalo, self.parar, self.tentativas, self.fio = intervalo_s, threading.Event(), {}, None

    def _vigiar(self):
        while not self.parar.is_set():
            try:
                import psutil
                for p in psutil.Process().children(recursive=True):
                    chave = (p.pid, p.create_time())
                    if self.tentativas.get(chave, 0) < 3:
                        self.tentativas[chave] = 3 if _liberar(p.pid) else self.tentativas.get(chave, 0) + 1
            except Exception:  # processo que acabou no meio, ou qualquer outra coisa: só se perde velocidade
                pass
            self.parar.wait(self.intervalo)

    def __enter__(self):
        if sys.platform == "win32":
            try:
                fio = threading.Thread(target=self._vigiar, daemon=True)
                fio.start()
                self.fio = fio
            except RuntimeError:  # sem memória para o fio: a rodada segue, na velocidade que o Windows der
                pass
        return self

    def __exit__(self, *a):
        self.parar.set()
        if self.fio:
            self.fio.join(5)
        return False
