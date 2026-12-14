"""Temperatura e condicao do tempo da sua cidade para o painel (Open-Meteo: gratis, sem chave nem cadastro).

So saem para a rede as coordenadas da CIDADE (arredondadas) para api.open-meteo.com e, quando o senhor avisa que esta em
outro lugar, o NOME da cidade para geocoding-api.open-meteo.com; nada do usuario, do historico ou do Claude. Consulta no maximo uma vez por hora; se falhar, tenta de novo em 5 min e,
enquanto isso, mostra o ultimo dado (ate 6 h) em vez de sumir.
"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

URL = "https://api.open-meteo.com/v1/forecast"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
TTL_PADRAO = 3600         # 1 h entre consultas
TTL_ERRO = 300            # depois de uma falha, tenta de novo em 5 min
VELHO_MAX = 6 * 3600

# codigo WMO -> (resumo em portugues, icone). O icone de ceu limpo/parcial troca por lua a noite (ver `descrever`).
WMO = {
    0: ("Céu limpo", "sol"), 1: ("Quase limpo", "sol"), 2: ("Parcialmente nublado", "nuvem-sol"), 3: ("Nublado", "nuvem"),
    45: ("Neblina", "neblina"), 48: ("Neblina", "neblina"),
    51: ("Garoa fraca", "chuva"), 53: ("Garoa", "chuva"), 55: ("Garoa forte", "chuva"),
    56: ("Garoa gelada", "chuva"), 57: ("Garoa gelada", "chuva"),
    61: ("Chuva fraca", "chuva"), 63: ("Chuva", "chuva"), 65: ("Chuva forte", "chuva"),
    66: ("Chuva gelada", "chuva"), 67: ("Chuva gelada", "chuva"),
    71: ("Neve fraca", "neve"), 73: ("Neve", "neve"), 75: ("Neve forte", "neve"), 77: ("Granizo fino", "neve"),
    80: ("Pancadas de chuva", "chuva"), 81: ("Pancadas de chuva", "chuva"), 82: ("Pancadas fortes", "chuva"),
    85: ("Pancadas de neve", "neve"), 86: ("Pancadas de neve", "neve"),
    95: ("Tempestade", "tempestade"), 96: ("Tempestade com granizo", "tempestade"), 99: ("Tempestade com granizo", "tempestade"),
}


def descrever(codigo, dia: bool = True) -> tuple[str, str]:
    """(resumo, icone) para o codigo WMO; desconhecido vira 'Tempo indefinido'."""
    texto, icone = WMO.get(codigo if isinstance(codigo, int) and not isinstance(codigo, bool) else -1, ("Tempo indefinido", "nuvem"))
    if not dia:
        icone = {"sol": "lua", "nuvem-sol": "nuvem-lua"}.get(icone, icone)
    return texto, icone


def coordenadas(cfg: dict) -> tuple[float, float] | None:
    """(lat, lon) validas do config, ou None (clima desligado ou mal configurado)."""
    try:
        lat, lon = float(cfg["lat"]), float(cfg["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (round(lat, 2), round(lon, 2)) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _http(lat: float, lon: float) -> dict:
    q = urllib.parse.urlencode({"latitude": lat, "longitude": lon, "current": "temperature_2m,weather_code,is_day",
                                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
                                "forecast_days": 2, "timezone": "auto"})
    req = urllib.request.Request(f"{URL}?{q}", headers={"User-Agent": "jarvis-voz-painel", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 (URL fixa, https)
        return json.loads(r.read(200_000))


def resumir(dados: dict, cidade: str = "") -> dict:
    atual = dados.get("current") if isinstance(dados, dict) else None
    temp = atual.get("temperature_2m") if isinstance(atual, dict) else None
    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not -60 <= temp <= 60:
        return {"ok": False, "motivo": "O serviço de clima não respondeu com a temperatura."}
    texto, icone = descrever(atual.get("weather_code"), bool(atual.get("is_day", 1)))
    return {"ok": True, "cidade": cidade[:40], "temp": round(temp), "condicao": texto, "icone": icone, "dias": _dias(dados)}


def _num(v, lo: float, hi: float):
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else None


def _dias(dados: dict) -> list[dict]:
    """Previsao de hoje e amanha: maxima, minima, chance de chuva (%) e condicao. Dado faltando vira None."""
    d = dados.get("daily") if isinstance(dados, dict) else None
    if not isinstance(d, dict):
        return []
    out = []
    for i in range(2):
        def v(k, i=i):
            lista = d.get(k)
            return lista[i] if isinstance(lista, list) and i < len(lista) else None
        cod = v("weather_code")
        out.append({"max": _num(v("temperature_2m_max"), -60, 60), "min": _num(v("temperature_2m_min"), -60, 60),
                    "chuva": _num(v("precipitation_probability_max"), 0, 100),
                    "condicao": descrever(cod)[0] if cod is not None else None})
    return out


class Clima:
    """Busca com cache: o painel pode perguntar a vontade, a rede so e usada uma vez por `ttl`."""

    def __init__(self, http: Callable[[float, float], dict] = _http, relogio: Callable[[], float] = time.time,
                 ttl: float = TTL_PADRAO) -> None:
        self._http, self._rel, self.ttl = http, relogio, ttl
        self._trava = threading.Lock()
        self._ate = 0.0
        self._chave: tuple | None = None   # (lat, lon, cidade) do dado guardado: trocar de cidade invalida o cache
        self._ultimo: dict | None = None
        self._quando = 0.0
        self._erro: dict | None = None

    def obter(self, cfg: dict) -> dict:
        coord = coordenadas(cfg)
        if coord is None:
            return {"ok": False, "desligado": True, "motivo": "Informe lat e lon da cidade em painel.clima."}
        cidade = str(cfg.get("cidade") or "")
        chave = (*coord, cidade)
        with self._trava:
            agora = self._rel()
            if chave != self._chave:
                self._chave, self._ultimo, self._erro, self._ate = chave, None, None, 0.0
            if agora >= self._ate:
                try:
                    novo = resumir(self._http(*coord), cidade)
                    if novo["ok"]:
                        self._ultimo, self._quando, self._erro, self._ate = novo, agora, None, agora + self.ttl
                    else:
                        self._erro, self._ate = novo, agora + TTL_ERRO
                except urllib.error.HTTPError as e:
                    self._erro, self._ate = {"ok": False, "motivo": f"Serviço de clima indisponível (HTTP {e.code})."}, agora + TTL_ERRO
                except (OSError, ValueError):
                    self._erro, self._ate = {"ok": False, "motivo": "Sem conexão para ver o clima."}, agora + TTL_ERRO
            if self._ultimo and self._erro is None:
                return {**self._ultimo, "atualizado": int(self._quando)}
            if self._ultimo and agora - self._quando < VELHO_MAX:
                return {**self._ultimo, "atualizado": int(self._quando), "velho": True}
            return dict(self._erro or {"ok": False, "motivo": "Clima indisponível."})


_clima = Clima()


def obter(cfg: dict) -> dict:
    return _clima.obter(cfg)


# ------------------------------------------------------------------ por voz ("como esta o tempo?", "vai chover amanha?")
# Responde na hora com o mesmo dado do painel, sem o Claude (que pesquisava na web e levava ~12 s). Pergunta sobre outra
# cidade ou sobre alertas segue para o Claude.
_PERGUNTA = re.compile(
    r"previsao\s+do\s+tempo|(?:como|qual)\s+(?:esta|ta|vai\s+estar|vai\s+ficar|fica|sera|e|ficara)\s+o\s+(?:tempo|clima)"
    r"|^(?:e\s+)?o\s+(?:tempo|clima)(?:\s+(?:hoje|agora|amanha))?$|vai\s+chover|chove\s+(?:hoje|amanha)"
    r"|(?:qual\s+(?:e\s+)?)?a\s+temperatura(?:\s+(?:agora|hoje|amanha|la\s+fora|de\s+hoje|de\s+amanha))?$"
    r"|(?:esta|ta)\s+(?:frio|calor|chovendo)|(?:vai\s+)?(?:fazer|faz)\s+(?:frio|calor)")
_LUGAR = re.compile(r"\b(?:em|no|na|pra|para|de)\s+([a-z]+(?:\s+[a-z]+)?)")
_NAO_LUGAR = {"hoje", "amanha", "agora", "casa", "aqui", "fora", "la", "tarde", "noite", "manha", "semana", "hoje a", "tempo"}


def _norm(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9%]+", " ", t).strip()


def _outra_cidade(t: str, cidade: str) -> bool:
    c = _norm(cidade)
    if c and c in t:
        return False
    for m in _LUGAR.finditer(t):
        palavra = m.group(1).split()[0]
        if palavra not in _NAO_LUGAR and m.group(1) not in _NAO_LUGAR and palavra not in ("o", "a", "os", "as", "um", "uma"):
            return True
    return False


def _graus(n) -> str:
    return "1 grau" if n in (1, -1) else f"{n} graus"


def fala(dados: dict, amanha: bool = False) -> str | None:
    """Frase curta para falar; None se faltar o essencial."""
    if not dados.get("ok"):
        return None
    cidade = dados.get("cidade") or "aqui"
    dias = dados.get("dias") or []
    dia = dias[1 if amanha else 0] if len(dias) > (1 if amanha else 0) else {}
    partes = []
    if amanha:
        if dia.get("max") is None:
            return None
        cond = f", {dia['condicao'].lower()}" if dia.get("condicao") else ""
        partes.append(f"Amanhã em {cidade}{cond}, máxima de {_graus(dia['max'])}")
        if dia.get("min") is not None:
            partes[-1] += f" e mínima de {_graus(dia['min'])}"
    else:
        partes.append(f"Agora faz {_graus(dados['temp'])} em {cidade}, {str(dados['condicao']).lower()}")
        if dia.get("max") is not None:
            partes[-1] += f". Hoje a máxima é de {_graus(dia['max'])}"
            if dia.get("min") is not None:
                partes[-1] += f" e a mínima de {_graus(dia['min'])}"
    chuva = dia.get("chuva")
    if chuva is not None:
        partes.append("sem previsão de chuva" if chuva < 10 else f"com {chuva} por cento de chance de chuva")
    texto = ", ".join(partes)
    if dados.get("velho"):
        texto += ", segundo a última consulta"
    return texto + ", senhor."


def responder(texto: str, cfg: dict, obter_dados: Callable[[dict], dict] | None = None) -> str | None:
    """Resposta falada para perguntas sobre o tempo da cidade do config; None segue para o Claude."""
    t = _norm(texto)
    if not t or len(t) > 80 or not cfg.get("enabled", True) or not cfg.get("voz", True):
        return None
    if not _PERGUNTA.search(t) or "alerta" in t or "semana" in t or _outra_cidade(t, str(cfg.get("cidade") or "")):
        return None
    if coordenadas(cfg) is None:
        return None
    try:
        dados = (obter_dados or obter)(cfg)
    except Exception:  # noqa: BLE001 (sem clima: o Claude responde)
        return None
    return fala(dados, amanha="amanha" in t)


# ------------------------------------------------------------------ "estou em Cataguases": o clima acompanha o senhor
# Nao ha rastreamento de localizacao: o senhor avisa por voz ou clica na cidade no painel, e "voltei" desfaz. A escolha
# fica em .estado/clima_local.json e vale por cima de `painel.clima`.
UFS = {"ac": "Acre", "al": "Alagoas", "ap": "Amapá", "am": "Amazonas", "ba": "Bahia", "ce": "Ceará", "df": "Distrito Federal",
       "es": "Espírito Santo", "go": "Goiás", "ma": "Maranhão", "mt": "Mato Grosso", "ms": "Mato Grosso do Sul",
       "mg": "Minas Gerais", "pa": "Pará", "pb": "Paraíba", "pr": "Paraná", "pe": "Pernambuco", "pi": "Piauí",
       "rj": "Rio de Janeiro", "rn": "Rio Grande do Norte", "rs": "Rio Grande do Sul", "ro": "Rondônia", "rr": "Roraima",
       "sc": "Santa Catarina", "sp": "São Paulo", "se": "Sergipe", "to": "Tocantins"}
POPULACAO_MINIMA = 5000   # sem o estado, so aceita cidade deste porte: evita que "estou em reuniao" vire um povoado

_ABRE = r"^(?:(?:bom\s+dia|boa\s+tarde|boa\s+noite)\s+)?(?:jarvis\s+)?"
_ESTOU = re.compile(_ABRE + r"(?:(?:nesse|neste)\s+momento\s+|agora\s+|hoje\s+)?(?:eu\s+)?(?:estou|to|tou)\s+"
                    r"(?:agora\s+|hoje\s+)?(?:aqui\s+)?(?:em|na\s+cidade\s+de)\s+(?P<c>[a-z ]{2,50}?)(?:\s+(?:agora|hoje))?$")
_MUDE = re.compile(_ABRE + r"(?:mude|muda|troque|troca|coloque|coloca|atualize|atualiza|ajuste|ajusta)\s+(?:o\s+)?"
                   r"(?:clima|tempo|cidade)(?:\s+do\s+clima)?\s+(?:para|pra)\s+(?P<c>[a-z ]{2,50})$")
_CASA = re.compile(_ABRE + r"(?:eu\s+)?(?:ja\s+)?(?:voltei(?:\s+(?:para|pra)\s+casa)?|(?:estou|to)\s+(?:em\s+casa|de\s+volta)"
                   r"|(?:volte|volta)\s+(?:o\s+)?(?:clima|tempo)\s+(?:para|pra)\s+casa|clima\s+de\s+casa)$")
_NAO_E_CIDADE = {"um", "uma", "o", "a", "reuniao", "casa", "obra", "ligacao", "campo", "transito", "viagem", "ferias",
                 "almoco", "duvida", "aula", "call", "treinamento", "manutencao", "cima", "baixo", "paz", "atraso", "outra",
                 "outro", "meu", "minha", "duas", "dois", "frente", "pe", "horario"}


def separar_uf(texto: str) -> tuple[str, str]:
    """"cataguases mg" / "cataguases minas gerais" -> ("cataguases", "mg"); sem estado -> (nome, "")."""
    t = _norm(texto)
    for uf, estado in sorted(UFS.items(), key=lambda kv: -len(kv[1])):
        for fim in (" " + _norm(estado), " " + uf):
            if t.endswith(fim) and len(t) > len(fim):
                return t[: -len(fim)].strip(), uf
    return t, ""


def comando_local(texto: str) -> tuple[str, str, bool] | None:
    """Frase -> ("ir", cidade, pedido_explicito), ("casa", "", True) ou None."""
    t = _norm(texto)
    if not t or len(t) > 90:
        return None
    if _CASA.match(t):
        return "casa", "", True
    m = _MUDE.match(t)
    if m:
        return ("casa", "", True) if m.group("c") == "casa" else ("ir", m.group("c"), True)
    m = _ESTOU.match(t)
    if m and m.group("c").split()[0] not in _NAO_E_CIDADE:
        return "ir", m.group("c"), False
    return None


def _http_geo(nome: str) -> dict:
    q = urllib.parse.urlencode({"name": nome, "count": 10, "language": "pt", "format": "json"})
    req = urllib.request.Request(f"{GEO_URL}?{q}", headers={"User-Agent": "jarvis-voz-painel", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 (URL fixa, https)
        return json.loads(r.read(200_000))


def geocodificar(texto: str, http: Callable[[str], dict] | None = None) -> dict | None:
    """Nome (com estado opcional) -> {"cidade", "estado", "lat", "lon"} de uma cidade brasileira; None se nao achar.
    Erros de rede sobem (OSError/ValueError)."""
    nome, uf = separar_uf(texto)
    if not nome:
        return None
    achados = (http or _http_geo)(nome).get("results") or []
    bons = []
    for r in achados:
        if not isinstance(r, dict) or r.get("country_code") != "BR" or _norm(str(r.get("name", ""))) != nome:
            continue
        if uf and _norm(str(r.get("admin1", ""))) != _norm(UFS[uf]):
            continue
        if not uf and (r.get("population") or 0) < POPULACAO_MINIMA:
            continue
        if coordenadas({"lat": r.get("latitude"), "lon": r.get("longitude")}):
            bons.append(r)
    if not bons:
        return None
    r = max(bons, key=lambda x: x.get("population") or 0)
    lat, lon = coordenadas({"lat": r["latitude"], "lon": r["longitude"]})
    return {"cidade": str(r["name"])[:40], "estado": str(r.get("admin1") or "")[:40], "lat": lat, "lon": lon}


def com_local(cfg: dict, arquivo: Path) -> dict:
    """`painel.clima` com a cidade escolhida por cima (marca "fora": True)."""
    try:
        d = json.loads(Path(arquivo).read_text(encoding="utf-8"))
        if coordenadas(d) is None or not d.get("cidade"):
            return cfg
    except (OSError, ValueError, AttributeError, TypeError):
        return cfg
    return {**cfg, "cidade": str(d["cidade"]), "lat": d["lat"], "lon": d["lon"], "fora": True}


def mudar_local(texto: str, arquivo: Path, http: Callable[[str], dict] | None = None) -> tuple[str, dict | None]:
    """Grava a cidade escolhida -> ("ok", local); "casa"/vazio apaga -> ("casa", None); ("nao_achei"|"sem_rede", None)."""
    arquivo = Path(arquivo)
    if _norm(texto) in ("", "casa", "em casa"):
        arquivo.unlink(missing_ok=True)
        return "casa", None
    try:
        local = geocodificar(texto, http)
    except (OSError, ValueError, AttributeError):
        return "sem_rede", None
    if local is None:
        return "nao_achei", None
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(json.dumps(local, ensure_ascii=False), encoding="utf-8")
    return "ok", local
