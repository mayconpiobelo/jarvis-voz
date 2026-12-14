"""Clima da cidade no painel: descricao, cache de 1 h, falhas e o que sai para a rede."""
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clima  # noqa: E402
from clima import Clima  # noqa: E402

CFG = {"enabled": True, "cidade": "Jundiaí", "lat": -23.19, "lon": -46.9}
RESP = {"current": {"time": "2026-11-24T08:00", "temperature_2m": 24.7, "weather_code": 2, "is_day": 1}}


class Relogio:
    t = 1000.0

    def __call__(self):
        return self.t


def _clima(respostas, rel, ttl=3600):
    chamadas = []

    def http(lat, lon):
        chamadas.append((lat, lon))
        r = respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    return Clima(http=http, relogio=rel, ttl=ttl), chamadas


def test_descrever_condicoes_e_noite():
    assert clima.descrever(2) == ("Parcialmente nublado", "nuvem-sol")
    assert clima.descrever(2, dia=False) == ("Parcialmente nublado", "nuvem-lua")
    assert clima.descrever(0, dia=False) == ("Céu limpo", "lua")
    assert clima.descrever(63) == ("Chuva", "chuva")
    assert clima.descrever(95)[1] == "tempestade"
    assert clima.descrever(1234) == ("Tempo indefinido", "nuvem") and clima.descrever(None)[0] == "Tempo indefinido"
    assert clima.descrever(True)[0] == "Tempo indefinido"
    for codigo, (texto, icone) in clima.WMO.items():           # todo codigo tem texto e um icone que o painel desenha
        assert texto and icone in {"sol", "nuvem-sol", "nuvem", "neblina", "chuva", "neve", "tempestade"}, codigo


def test_resumir_arredonda_e_rejeita_lixo():
    r = clima.resumir(RESP, "Jundiaí")
    assert r == {"ok": True, "cidade": "Jundiaí", "temp": 25, "condicao": "Parcialmente nublado", "icone": "nuvem-sol",
                 "dias": []}
    assert clima.resumir({"current": {**RESP["current"], "is_day": 0}})["icone"] == "nuvem-lua"
    assert clima.resumir({"current": {"temperature_2m": -0.4, "weather_code": 0}})["temp"] == 0
    for lixo in ({}, None, {"current": None}, {"current": {"temperature_2m": "quente"}}, {"current": {"temperature_2m": 999}},
                 {"current": {"temperature_2m": True}}):
        assert clima.resumir(lixo)["ok"] is False


def test_coordenadas_validas_e_arredondadas():
    assert clima.coordenadas({"lat": -23.1857, "lon": -46.8978}) == (-23.19, -46.9)      # so a cidade, nunca um ponto exato
    assert clima.coordenadas({"lat": "-23.5", "lon": "-46.6"}) == (-23.5, -46.6)
    for ruim in ({}, {"lat": 1}, {"lat": 91, "lon": 0}, {"lat": 0, "lon": 181}, {"lat": "x", "lon": 1}, {"lat": None, "lon": None}):
        assert clima.coordenadas(ruim) is None


def test_consulta_a_rede_so_uma_vez_por_hora():
    rel = Relogio()
    c, chamadas = _clima([RESP, RESP], rel)
    a = c.obter(CFG)
    assert a["ok"] and a["temp"] == 25 and a["cidade"] == "Jundiaí" and a["atualizado"] == 1000
    rel.t += 3599
    assert c.obter(CFG) == a and len(chamadas) == 1                       # dentro da hora: so o cache
    rel.t += 2
    c.obter(CFG)
    assert chamadas == [(-23.19, -46.9)] * 2                              # passou da hora: consulta de novo


def test_falha_tenta_em_5_minutos_e_mostra_o_ultimo_dado():
    rel = Relogio()
    c, chamadas = _clima([RESP, OSError("sem rede"), RESP], rel)
    c.obter(CFG)
    rel.t += 3601
    r = c.obter(CFG)
    assert r["ok"] and r["velho"] is True and r["temp"] == 25             # sem rede: nao some, marca como velho
    rel.t += 100
    c.obter(CFG)
    assert len(chamadas) == 2                                             # ainda nao passaram os 5 min
    rel.t += clima.TTL_ERRO
    r = c.obter(CFG)
    assert len(chamadas) == 3 and "velho" not in r


def test_sem_dado_bom_devolve_o_motivo_e_dado_muito_velho_some():
    rel = Relogio()
    c, _ = _clima([urllib.error.HTTPError("u", 500, "x", {}, None)], rel)
    r = c.obter(CFG)
    assert r["ok"] is False and "500" in r["motivo"]
    c2, _ = _clima([RESP, OSError("x"), OSError("x")], rel)
    c2.obter(CFG)
    rel.t += clima.VELHO_MAX + 3700
    assert c2.obter(CFG)["ok"] is False


def test_trocar_de_cidade_nao_mostra_o_clima_da_outra():
    rel = Relogio()
    outra = {"current": {"temperature_2m": 10.2, "weather_code": 3, "is_day": 1}}
    c, chamadas = _clima([RESP, outra], rel)
    assert c.obter(CFG)["temp"] == 25
    r = c.obter({**CFG, "cidade": "Curitiba", "lat": -25.43, "lon": -49.27})
    assert r["temp"] == 10 and r["cidade"] == "Curitiba" and chamadas[-1] == (-25.43, -49.27)


def test_sem_coordenadas_fica_desligado_sem_chamar_a_rede():
    c, chamadas = _clima([], Relogio())
    r = c.obter({"enabled": True, "cidade": "X"})
    assert r["ok"] is False and r["desligado"] is True and chamadas == []


def test_so_as_coordenadas_da_cidade_vao_para_a_rede(monkeypatch):
    visto = {}

    class Resp:
        def read(self, n=-1):
            return b'{"current": {"temperature_2m": 20, "weather_code": 0, "is_day": 1}}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def falso(req, timeout=0):
        visto["url"], visto["cab"] = req.full_url, dict(req.header_items())
        return Resp()

    monkeypatch.setattr(clima.urllib.request, "urlopen", falso)
    assert clima._http(-23.19, -46.9)["current"]["temperature_2m"] == 20
    assert visto["url"].startswith("https://api.open-meteo.com/") and "latitude=-23.19" in visto["url"]
    assert not any(k.lower() in ("authorization", "cookie") for k in visto["cab"])


DIARIO = {**RESP, "daily": {"temperature_2m_max": [28.6, 26.2], "temperature_2m_min": [17.6, 16.9],
                            "precipitation_probability_max": [80, 5], "weather_code": [80, 1]}}


def test_previsao_de_hoje_e_amanha():
    r = clima.resumir(DIARIO, "Jundiaí")
    assert r["dias"] == [{"max": 29, "min": 18, "chuva": 80, "condicao": "Pancadas de chuva"},
                         {"max": 26, "min": 17, "chuva": 5, "condicao": "Quase limpo"}]
    assert clima.resumir({**RESP, "daily": {"temperature_2m_max": ["x"]}})["dias"][0]["max"] is None


def _resp(frase, dados=None):
    dados = dados if dados is not None else clima.resumir(DIARIO, "Jundiaí")
    return clima.responder(frase, CFG, obter_dados=lambda cfg: dados)


def test_voz_responde_o_tempo_da_cidade_na_hora():
    r = _resp("Bom dia! Qual a previsão do tempo?")
    assert r == ("Agora faz 25 graus em Jundiaí, parcialmente nublado. Hoje a máxima é de 29 graus e a mínima de 18 graus, "
                 "com 80 por cento de chance de chuva, senhor.")
    for f in ("como está o tempo", "vai chover hoje?", "qual a temperatura agora", "está frio lá fora?",
              "como está o tempo em Jundiaí", "o tempo"):
        assert _resp(f) and _resp(f).startswith("Agora faz 25 graus"), f
    a = _resp("vai chover amanhã?")
    assert a.startswith("Amanhã em Jundiaí, quase limpo, máxima de 26 graus e mínima de 17 graus") and "sem previsão de chuva" in a


def test_voz_deixa_para_o_claude_o_que_nao_e_do_painel():
    for f in ("previsão do tempo em São Paulo", "vai chover em Campinas amanhã", "tem alerta de tempestade hoje",
              "previsão do tempo para a semana", "quanto tempo leva para chegar em Campinas", "tempo de resposta do servidor",
              "qual a temperatura ideal do forno para pizza", "pausa a música"):
        assert _resp(f) is None, f
    assert _resp("como está o tempo", {"ok": False, "motivo": "sem rede"}) is None
    assert clima.responder("como está o tempo", {**CFG, "voz": False}, obter_dados=lambda c: 1 / 0) is None
    assert clima.responder("como está o tempo", {"cidade": "X"}, obter_dados=lambda c: 1 / 0) is None
    assert clima.responder("como está o tempo", CFG, obter_dados=lambda c: 1 / 0) is None   # erro: segue para o Claude


def test_voz_avisa_quando_o_dado_e_antigo():
    d = {**clima.resumir(DIARIO, "Jundiaí"), "velho": True}
    assert _resp("como está o tempo", d).endswith("segundo a última consulta, senhor.")


def _geo(*achados):
    return lambda nome: {"results": list(achados)}


CATA = {"name": "Cataguases", "country_code": "BR", "admin1": "Minas Gerais", "population": 66261,
        "latitude": -21.38917, "longitude": -42.69667}


def test_frases_de_mudanca_de_cidade():
    ir = {"nesse momento estou em Cataguases - MG": "cataguases mg", "Jarvis, estou em Juiz de Fora": "juiz de fora",
          "Bom dia Jarvis, agora eu tô em São José dos Campos": "sao jose dos campos"}
    for frase, cidade in ir.items():
        assert clima.comando_local(frase) == ("ir", cidade, False), frase
    assert clima.comando_local("muda o clima para Ubá") == ("ir", "uba", True)
    for f in ("voltei", "voltei para casa", "estou em casa", "Jarvis, estou de volta", "clima de casa", "muda o clima para casa"):
        assert clima.comando_local(f) == ("casa", "", True), f
    for f in ("estou em reunião", "estou em uma obra da ISA", "estou em casa do João amanhã cedo", "como está o tempo",
              "estou com fome", "anote que estou em Cataguases e preciso ligar"):
        assert clima.comando_local(f) is None, f


def test_geocodificar_escolhe_a_cidade_certa():
    assert clima.separar_uf("Cataguases - MG") == ("cataguases", "mg")
    assert clima.separar_uf("São Paulo") == ("sao paulo", "")
    r = clima.geocodificar("cataguases mg", _geo({**CATA, "admin1": "Bahia", "population": 999999}, CATA))
    assert r == {"cidade": "Cataguases", "estado": "Minas Gerais", "lat": -21.39, "lon": -42.7}
    assert clima.geocodificar("cataguases", _geo({**CATA, "country_code": "PT"})) is None
    assert clima.geocodificar("cataguases", _geo({**CATA, "population": 100})) is None      # povoado sem o estado: nao
    assert clima.geocodificar("cataguases mg", _geo({**CATA, "population": 100}))            # com o estado: sim
    assert clima.geocodificar("catagua", _geo(CATA)) is None and clima.geocodificar("x", lambda n: {}) is None


def test_mudar_de_cidade_e_voltar(tmp_path):
    arq = tmp_path / "local.json"
    assert clima.com_local(CFG, arq) == CFG
    situacao, local = clima.mudar_local("Cataguases MG", arq, _geo(CATA))
    assert situacao == "ok" and local["cidade"] == "Cataguases"
    atual = clima.com_local(CFG, arq)
    assert atual["cidade"] == "Cataguases" and atual["lat"] == -21.39 and atual["fora"] and atual["enabled"]
    assert clima.mudar_local("nao existe", arq, _geo())[0] == "nao_achei"
    assert clima.com_local(CFG, arq)["cidade"] == "Cataguases"                              # erro nao apaga a escolha
    assert clima.mudar_local("x", arq, lambda n: (_ for _ in ()).throw(OSError()))[0] == "sem_rede"
    assert clima.mudar_local("casa", arq)[0] == "casa" and clima.com_local(CFG, arq) == CFG
    arq.write_text("lixo", encoding="utf-8")
    assert clima.com_local(CFG, arq) == CFG
