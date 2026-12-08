"""Fala em fluxo: a voz comeca na primeira frase pronta, sem esperar o Claude terminar a resposta (sem som, sem rede)."""
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jarvis  # noqa: E402


@pytest.fixture()
def voz(monkeypatch):
    """gerar() de mentira que anota as frases; tocar() mudo."""
    ditas: list[str] = []
    primeira = threading.Event()

    def gerar(frase):
        ditas.append(frase)
        primeira.set()
        return np.zeros(16, dtype=np.float32), 16000

    monkeypatch.setattr(jarvis, "tocar", lambda audio, sr: None)
    monkeypatch.setitem(jarvis.CFG, "max_spoken_chars", 700)
    return gerar, ditas, primeira


def test_primeira_frase_vai_para_a_voz_antes_do_fim_da_resposta(voz):
    gerar, ditas, primeira = voz
    comecou = threading.Event()
    f = jarvis.FalaContinua(gerar, ao_comecar=comecou.set)
    for pedaco in ("Hoje em Jundiaí ", "faz sol, senhor. ", "Amanhã ", "deve chover"):
        f.texto(pedaco)
    assert primeira.wait(5) and comecou.wait(5)             # ja falando, e o Claude ainda nao terminou
    assert ditas == ["Hoje em Jundiaí faz sol, senhor."]
    f.fim_de_bloco()                                        # fim do bloco de texto: a ultima frase sai mesmo sem ponto
    f.terminar()
    assert ditas == ["Hoje em Jundiaí faz sol, senhor.", "Amanhã deve chover"]


def test_texto_antes_de_ferramenta_e_resposta_final_sao_falados_em_ordem(voz):
    gerar, ditas, _ = voz
    f = jarvis.FalaContinua(gerar)
    f.texto("Vou consultar a agenda, senhor")
    f.fim_de_bloco()
    f.texto("O senhor tem duas reuniões hoje.")
    f.terminar()
    assert ditas == ["Vou consultar a agenda, senhor", "O senhor tem duas reuniões hoje."]


def test_limpa_markdown_e_para_nas_fontes_da_pesquisa(voz):
    gerar, ditas, _ = voz
    f = jarvis.FalaContinua(gerar)
    f.texto("**Chove** em [Jundiaí](https://x.com) hoje, senhor.\n\nSources:\n- [Clima Tempo](https://y.com)\n- [INMET](https://z.com)\n")
    f.terminar()
    assert ditas == ["Chove em Jundiaí hoje, senhor."]


def test_resposta_longa_para_no_limite_e_avisa(voz, monkeypatch):
    gerar, ditas, _ = voz
    f = jarvis.FalaContinua(gerar, limite=60)
    f.texto("Primeira frase com umas trinta letras. Segunda frase com outras trinta letras. Terceira frase que nao cabe. ")
    f.terminar()
    assert ditas[-1] == "O restante esta salvo no arquivo." and not any("Terceira" in d for d in ditas)


def test_sem_texto_nao_abre_a_voz(voz):
    gerar, ditas, _ = voz
    f = jarvis.FalaContinua(gerar)
    f.fim_de_bloco()
    f.terminar()
    assert not f.iniciou and ditas == []


def test_eventos_parciais_do_claude_chegam_ao_ouvinte():
    recebidos = []
    evs = [
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Olá"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{"}}},
        {"type": "stream_event", "event": {"type": "content_block_stop"}},
    ]
    for ev in evs:
        assert jarvis._acompanhar_evento(ev, [], recebidos.append) is None
    assert recebidos == ["Olá", None]
    assert jarvis._acompanhar_evento(evs[0], []) is None    # sem ouvinte (celular): ignora
    assert jarvis._acompanhar_evento({"type": "result", "result": "x"}, [], recebidos.append)["result"] == "x"


def test_flag_de_mensagens_parciais_so_com_voz_que_fala_em_fluxo(monkeypatch):
    monkeypatch.setitem(jarvis.CFG, "tts_engine", "fish")
    monkeypatch.setitem(jarvis.CFG, "falar_enquanto_pensa", True)
    assert "--include-partial-messages" in jarvis._claude_args({})[0]
    monkeypatch.setitem(jarvis.CFG, "falar_enquanto_pensa", False)
    assert "--include-partial-messages" not in jarvis._claude_args({})[0]
    monkeypatch.setitem(jarvis.CFG, "falar_enquanto_pensa", True)
    monkeypatch.setitem(jarvis.CFG, "tts_engine", "sapi")              # voz do Windows nao gera por frase
    assert "--include-partial-messages" not in jarvis._claude_args({})[0]


def test_fala_final_tambem_ignora_as_fontes():
    assert jarvis.clean_for_speech("Vai chover, senhor.\nSources:\n- [A](https://a.com)") == "Vai chover, senhor."
