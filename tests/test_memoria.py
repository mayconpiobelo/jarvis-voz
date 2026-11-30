"""Economia de memoria: o modelo de voz sai da memoria quando fica parado e volta sozinho no proximo uso."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jarvis  # noqa: E402


@pytest.fixture()
def modelo(monkeypatch):
    monkeypatch.setitem(jarvis.CFG, "stt_liberar_min", 10)
    monkeypatch.setattr(jarvis, "_whisper", object())
    monkeypatch.setattr(jarvis, "_whisper_uso", 1000.0)
    yield


def test_libera_o_modelo_depois_do_tempo_parado(modelo):
    assert jarvis.liberar_whisper_ocioso(agora=1000.0 + 9 * 60) is False
    assert jarvis._whisper is not None
    assert jarvis.liberar_whisper_ocioso(agora=1000.0 + 10 * 60 + 1) is True
    assert jarvis._whisper is None


def test_nao_libera_no_meio_de_uma_conversa(modelo):
    assert jarvis._busy.acquire(blocking=False)
    try:
        assert jarvis.liberar_whisper_ocioso(agora=1000.0 + 3600) is False
        assert jarvis._whisper is not None
    finally:
        jarvis._busy.release()


def test_zero_desliga_a_liberacao(modelo, monkeypatch):
    monkeypatch.setitem(jarvis.CFG, "stt_liberar_min", 0)
    assert jarvis.liberar_whisper_ocioso(agora=1000.0 + 99999) is False


@pytest.mark.parametrize("valor,esperado", [(None, 10.0), ("abc", 10.0), (-5, 0.0), (30, 30.0)])
def test_valor_de_config_estranho_nao_quebra(monkeypatch, valor, esperado):
    monkeypatch.setitem(jarvis.CFG, "stt_liberar_min", valor)
    assert jarvis.stt_liberar_min() == esperado


def test_pedir_o_modelo_marca_o_uso(monkeypatch):
    monkeypatch.setattr(jarvis, "_whisper", object())
    monkeypatch.setattr(jarvis, "_whisper_uso", 0.0)
    jarvis.get_whisper()
    assert time.monotonic() - jarvis._whisper_uso < 5


def test_exemplo_de_config_traz_a_opcao():
    import json

    cfg = json.loads((Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8"))
    assert cfg["stt_liberar_min"] == 10
