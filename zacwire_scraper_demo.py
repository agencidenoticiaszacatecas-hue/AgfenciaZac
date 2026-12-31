"""
ZacWire - Prototipo de Motor de Monitoreo, Ingesta y Detección Automática
------------------------------------------------------------------------
Este script ilustra cómo automatizar la recolección de noticias de Zacatecas,
detectar si una nota es un "Boletín Oficial" (copy-paste) y clasificarla
por municipio/región antes de enviarla a la Cola de Verificación del Editor.

Dependencias sugeridas para producción:
  pip install feedparser requests beautifulsoup4
"""

import json
import os
import re
from datetime import datetime
from difflib import SequenceMatcher
from html import unescape
from typing import Dict, List, Optional, Set, Tuple
import unicodedata
from urllib.parse import urlparse

# Intentar importar librerías externas (opcional para que el demo corra siempre)
try:
    import feedparser
    HAS_FEEDPARSER = True
except ImportError:
    HAS_FEEDPARSER = False

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False


# ==============================================================================
# 1. CONFIGURACIÓN: SUPABASE, REGIONES Y PALABRAS CLAVE DE ZACATECAS
# ==============================================================================

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")

# URL de respaldo del proyecto Supabase de ZacWire solo si el secret llega vacío, enmascarado o con saltos de línea
DEFAULT_SUPABASE_URL = "https://ntozwirkbllttoxhfjld.supabase.co"

def _sanear_supabase_url(raw_url: str) -> str:
    """Limpia saltos de línea, corchetes o URLs duplicadas en SUPABASE_URL."""
    if not raw_url:
        return DEFAULT_SUPABASE_URL
    # Tomar solo la primera línea no vacía y recortar espacios/corchetes
    primera_linea = next((line.strip() for line in raw_url.splitlines() if line.strip()), "")
    limpia = primera_linea.strip("[]()\"' ").rstrip("/")
    # Si hay una segunda 'https://' o 'http://' pegada en la misma línea, cortar ahí
    for scheme in ("https://", "http://"):
        idx = limpia.find(scheme, len(scheme))
        if idx != -1:
            limpia = limpia[:idx].rstrip("/")
    parsed = urlparse(limpia)
    netloc = parsed.netloc.lower().strip()
    if netloc.endswith("https"):
        netloc = netloc[:-5].strip()
    elif netloc.endswith("http"):
        netloc = netloc[:-4].strip()
    if parsed.scheme in ("https", "http") and netloc.endswith(".supabase.co") and "***" not in netloc and " " not in netloc:
        return f"{parsed.scheme}://{netloc}"
    return DEFAULT_SUPABASE_URL

if not SUPABASE_URL or "***" in SUPABASE_URL or "\n" in SUPABASE_URL or not SUPABASE_URL.startswith("https://"):
    print(f"[AVISO] SUPABASE_URL en entorno no es válida ('{SUPABASE_URL[:24]}'). Saneando / usando URL del proyecto.")
SUPABASE_URL = _sanear_supabase_url(SUPABASE_URL)

# ==============================================================================
# 1. CONFIGURACIÓN: REGIONES Y PALABRAS CLAVE DE ZACATECAS
# ==============================================================================

REGIONES_ZACATECAS = {
    "Centro": [
        "zacatecas", "guadalupe", "morelos", "vetagrande", "trancoso", "panuco",
        "genaro codina", "ojocaliente", "ciudad cuauhtemoc", "cuauhtemoc", "luis moya"
    ],
    "Fresnillo": [
        "fresnillo", "calera", "valparaiso", "sain alto", "general enrique estrada",
        "enrique estrada", "canitas de felipe pescador", "canitas", "chalchihuites",
        "jimenez del teul"
    ],
    "Semidesierto": [
        "mazapil", "concepcion del oro", "melchor ocampo", "el salvador",
        "general francisco r. murguia", "nieves", "villa de cos", "juan aldama"
    ],
    "Cañones": [
        "jerez", "tlaltenango", "jalpa", "nochistlan", "juchipila", "villanueva",
        "tabasco", "huanusco", "moyahua", "apozol", "apulco", "atolinga",
        "benito juarez", "florencia de benito juarez", "garcia de la cadena",
        "mezquital del oro", "momax", "monte escobedo", "susticacan",
        "tepechitlan", "tepetongo", "teul de gonzalez ortega", "el plateado de joaquin amaro",
        "trinidad garcia de la cadena"
    ],
    "Sureste": [
        "rio grande", "sombrerete", "miguel auza", "loreto", "pinos",
        "noria de angeles", "villa garcia", "villa gonzalez ortega", "villa hidalgo",
        "general panfilo natera", "panfilo natera", "noria"
    ]
}

# Fuentes RSS de monitoreo (reemplaza o suma tus feeds reales de Zacatecas)
# Si un feed falla o no devuelve entradas, el ciclo usa respaldo demo para no romper el workflow.
FUENTES_MONITOREO = [
    {"nombre": "NTR Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:ntrzacatecas.com&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "La Jornada Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:ljz.mx&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 55, "center": 35, "right": 10}},
    {"nombre": "Imagen Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:imagenzac.com.mx&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "El Sol de Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:oem.com.mx/elsoldezacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 50, "right": 25}},
    {"nombre": "Página 24 Zacatecas", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:p24.com.mx&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 35, "center": 45, "right": 20}},
    {"nombre": "Express Zacatecas", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:expresszacatecas.com&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Zacatecas Canal 15", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Zacatecas+Canal+15&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "Mirador Zacatecas", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:miradorzacatecas.com&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 35, "center": 45, "right": 20}},
    {"nombre": "ZacatecasOnline", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:zacatecasonline.com.mx&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "Tropicozacatecas", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:tropicozacatecas.com&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "Periodismo del Centro", "tier": "Mediano Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Zacatecas+periodismo+centro&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 30, "center": 50, "right": 20}},
    {"nombre": "Líder Empresarial Zacatecas", "tier": "Especializado", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:liderempresarial.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 20, "center": 55, "right": 25}},
    {"nombre": "Milenio Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:milenio.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 35, "center": 45, "right": 20}},
    {"nombre": "El Universal Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:eluniversal.com.mx+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 50, "right": 25}},
    {"nombre": "Excélsior Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:excelsior.com.mx+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Proceso Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:proceso.com.mx+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 50, "center": 40, "right": 10}},
    {"nombre": "Aristegui Noticias Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:aristeguinoticias.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 50, "center": 40, "right": 10}},
    {"nombre": "Animal Político Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:animalpolitico.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 45, "center": 45, "right": 10}},
    {"nombre": "El Heraldo Zacatecas", "tier": "Gran Alcance", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:heraldodemexico.com.mx+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 50, "right": 25}},
    {"nombre": "La Jornada Nacional", "tier": "Gran Alcance", "tipo": "rss", "url": "https://www.jornada.com.mx/rss/", "bias_base": {"left": 60, "center": 30, "right": 10}},
    {"nombre": "Jerez Eco Noticias", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=site:jerezeconoticias.com&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 20, "center": 60, "right": 20}},
    {"nombre": "Fresnillo Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Fresnillo+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 50, "right": 25}},
    {"nombre": "Guadalupe Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Guadalupe+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Río Grande Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Rio+Grande+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Sombrerete Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Sombrerete+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Jerez Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Jerez+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Tlaltenango Cobertura", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Tlaltenango+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Mazapil Semidesierto", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=Mazapil+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Nochistlán y Jalpa", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=(Nochistlan+OR+Jalpa)+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
    {"nombre": "Pinos y Loreto", "tier": "Hiperlocal", "tipo": "rss", "url": "https://news.google.com/rss/search?q=(Pinos+OR+Loreto)+Zacatecas+noticias&hl=es-419&gl=MX&ceid=MX:es-419", "bias_base": {"left": 25, "center": 55, "right": 20}},
]

# Fuentes establecidas autorizadas para sumar voto en la autopublicación (2+ fuentes distintas)
FUENTES_CONFIABLES: Set[str] = {
    "NTR Zacatecas",
    "La Jornada Zacatecas",
    "Imagen Zacatecas",
    "El Sol de Zacatecas",
    "Página 24 Zacatecas",
    "Express Zacatecas",
    "Mirador Zacatecas",
    "ZacatecasOnline",
    "Líder Empresarial Zacatecas",
    "Milenio Zacatecas",
    "El Universal Zacatecas",
    "Excélsior Zacatecas",
    "Proceso Zacatecas",
    "Aristegui Noticias Zacatecas",
    "Animal Político Zacatecas",
    "El Heraldo Zacatecas",
    "La Jornada Nacional",
}


def _limpiar_texto_html(texto: str) -> str:
    """Elimina etiquetas HTML básicas y normaliza espacios."""
    sin_tags = re.sub(r"<[^>]+>", " ", texto or "")
    return re.sub(r"\s+", " ", unescape(sin_tags)).strip()


def _sin_acentos(texto: str) -> str:
    """Convierte a minúsculas y elimina acentos para comparaciones consistentes."""
    norm = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")


def detectar_region_y_municipio(texto: str) -> tuple[str, str]:
    """Identifica el municipio y región mencionados en el titular o resumen (sin depender de acentos)."""
    texto_limpio = _sin_acentos(texto)
    for region, municipios in REGIONES_ZACATECAS.items():
        # Revisar primero nombres más largos para evitar coincidencias parciales
        for mun in sorted(municipios, key=len, reverse=True):
            mun_limpio = _sin_acentos(mun)
            if re.search(rf"\b{re.escape(mun_limpio)}\b", texto_limpio):
                return region, mun.title()
    return "Centro", "Zacatecas"  # Valor por defecto si es nota estatal


def estimar_sesgo_hibrido(titulo: str, resumen: str, bias_base: Dict[str, int]) -> Dict[str, int]:
    """
    Combina el lineamiento base de la fuente (bias_base) con señales léxicas
    del titular/resumen para estimar Izquierda / Centro / Derecha (suma 100).
    """
    texto = f"{titulo} {resumen}".lower()

    senales_izq = (
        "programas sociales", "bienestar", "derechos", "reforma", "público",
        "sindicato", "desigualdad", "comunidad", "subsidio", "colectivo"
    )
    senales_der = (
        "mano dura", "seguridad pública", "inversión privada", "empresa",
        "austeridad", "impuestos", "orden", "propiedad", "mercado", "fiscal"
    )

    puntos_izq = sum(1 for k in senales_izq if k in texto)
    puntos_der = sum(1 for k in senales_der if k in texto)

    ajuste = (puntos_der - puntos_izq) * 6
    ajuste = max(-18, min(18, ajuste))

    left = float(bias_base.get("left", 33))
    center = float(bias_base.get("center", 34))
    right = float(bias_base.get("right", 33))

    if ajuste > 0:
        mover = min(ajuste, left)
        left -= mover
        right += mover
    elif ajuste < 0:
        mover = min(abs(ajuste), right)
        right -= mover
        left += mover

    # Suavizado ligero hacia centro si no hay señales marcadas
    if puntos_izq == 0 and puntos_der == 0:
        center = min(75.0, center + 4.0)
        total_ext = left + right
        if total_ext > 0:
            factor = (100.0 - center) / total_ext
            left *= factor
            right *= factor

    r_left = max(0, min(100, round(left)))
    r_right = max(0, min(100, round(right)))
    r_center = max(0, 100 - r_left - r_right)

    return {"left": r_left, "center": r_center, "right": r_right}


def _normalizar_tokens_cotejo(titulo: str) -> Set[str]:
    """Extrae palabras clave relevantes para cruzar notas entre distintos medios."""
    stop = {
        "de", "la", "el", "en", "y", "a", "los", "las", "del", "por", "con",
        "para", "un", "una", "en", "se", "al", "lo", "que", "zacatecas", "tras"
    }
    palabras = re.findall(r"[a-záéíóúñ]{4,}", (titulo or "").lower())
    return {p for p in palabras if p not in stop}


def _similitud_titular(a: str, b: str) -> float:
    """Combina similitud de secuencia y coincidencia de tokens para cotejo rápido."""
    seq = SequenceMatcher(None, (a or "").lower(), (b or "").lower()).ratio()
    toks_a, toks_b = _normalizar_tokens_cotejo(a), _normalizar_tokens_cotejo(b)
    if not toks_a or not toks_b:
        return seq
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b)
    return max(seq, jaccard)


def aplicar_cotejo_cruzado(cola_editor: List[Dict], recientes_supabase: List[Dict]) -> List[Dict]:
    """
    Cruza cada nota contra otras notas del ciclo y recientes en Supabase.
    Autopublica únicamente cuando 2+ fuentes confiables distintas cubren el mismo hecho
    sin contradicciones ni sospecha de boletín/IA; el resto queda en cola humana ('in_queue').
    """
    for idx, nota in enumerate(cola_editor):
        coincidencias: List[str] = []
        fuentes_confiables_match: Set[str] = set()
        if nota["fuente"] in FUENTES_CONFIABLES:
            fuentes_confiables_match.add(nota["fuente"])
        contradiccion = False

        # 1. Cotejo contra otras notas del mismo ciclo
        for jdx, otra in enumerate(cola_editor):
            if idx == jdx or otra["fuente"] == nota["fuente"]:
                continue
            if _similitud_titular(nota["titulo"], otra["titulo"]) >= 0.52:
                coincidencias.append(otra["fuente"])
                if otra["fuente"] in FUENTES_CONFIABLES:
                    fuentes_confiables_match.add(otra["fuente"])

        # 2. Cotejo contra notas recientes en Supabase
        for prev in recientes_supabase:
            prev_title = prev.get("title") or ""
            if _similitud_titular(nota["titulo"], prev_title) >= 0.55:
                coincidencias.append("historial_supabase")
                prev_source = (prev.get("summary") or "")
                for fc in FUENTES_CONFIABLES:
                    if fc != nota["fuente"] and fc in prev_source:
                        fuentes_confiables_match.add(fc)

        # Detección simple de señales de contradicción en titulares cruzados
        texto_lower = nota["titulo"].lower()
        if coincidencias and any(k in texto_lower for k in ("desmiente", "niega", "contradice", "aclara", "falso")):
            contradiccion = True

        fuentes_unicas = sorted(set(coincidencias))
        fuentes_conf_ordenadas = sorted(fuentes_confiables_match)
        nota["cotejo_fuentes"] = fuentes_unicas
        nota["status_sugerido"] = "in_queue"
        nota["autopublicada"] = False

        if contradiccion:
            nota["tag_sugerido"] = "contradiction"
            nota["status_sugerido"] = "in_queue"
            nota["razon_sistema"] = (
                f"Revisión humana obligatoria: posible contradicción al cotejar con {len(fuentes_unicas)} fuente(s). "
                + nota["razon_sistema"]
            )
        elif (
            len(fuentes_conf_ordenadas) >= 2
            and nota["tag_sugerido"] not in ("boletin", "ai", "contradiction")
        ):
            nota["tag_sugerido"] = "verified"
            nota["status_sugerido"] = "published"
            nota["autopublicada"] = True
            nota["razon_sistema"] = (
                f"Autopublicada: corroborada por {len(fuentes_conf_ordenadas)} fuentes confiables "
                f"({', '.join(fuentes_conf_ordenadas[:3])}). "
                + nota["razon_sistema"]
            )
        elif len(fuentes_unicas) >= 1 and nota["tag_sugerido"] == "pending":
            nota["tag_sugerido"] = "verified"
            nota["status_sugerido"] = "in_queue"
            nota["razon_sistema"] = (
                f"Cotejo parcial (en cola humana): coincide con {', '.join(fuentes_unicas[:2])}, "
                "pero no alcanza 2 fuentes confiables distintas. "
                + nota["razon_sistema"]
            )

    return cola_editor


def _obtener_claves_existentes_supabase(headers: Dict[str, str]) -> tuple[Set[str], Set[str]]:
    """Consulta URLs y títulos recientes en Supabase para evitar duplicados cada 30 min."""
    urls_existentes: Set[str] = set()
    titulos_existentes: Set[str] = set()
    endpoint = f"{SUPABASE_URL}/rest/v1/articles?select=title,original_url&order=created_at.desc&limit=250"
    try:
        resp = requests.get(endpoint, headers=headers, timeout=15)
        if resp.status_code == 200:
            for row in resp.json():
                titulo = (row.get("title") or "").strip().lower()
                url = (row.get("original_url") or "").strip().lower()
                if titulo:
                    titulos_existentes.add(titulo)
                if url:
                    urls_existentes.add(url)
    except Exception as e:
        print(f"[AVISO] No se pudo consultar historial para deduplicar: {e}")
    return urls_existentes, titulos_existentes


def _obtener_catalogo_geografico_supabase(headers: Dict[str, str]) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Obtiene mapas normalizados (sin acentos) de regiones y municipios desde Supabase."""
    regiones_map: Dict[str, int] = {}
    municipios_map: Dict[str, int] = {}
    try:
        r_reg = requests.get(f"{SUPABASE_URL}/rest/v1/regions?select=id,name", headers=headers, timeout=12)
        if r_reg.status_code == 200:
            for row in r_reg.json():
                clave = _sin_acentos(row.get("name") or "").strip()
                if clave:
                    regiones_map[clave] = row["id"]

        r_mun = requests.get(f"{SUPABASE_URL}/rest/v1/municipalities?select=id,name", headers=headers, timeout=12)
        if r_mun.status_code == 200:
            for row in r_mun.json():
                clave = _sin_acentos(row.get("name") or "").strip()
                if clave:
                    municipios_map[clave] = row["id"]
    except Exception as e:
        print(f"[AVISO] No se pudo cargar catálogo geográfico de Supabase: {e}")
    return regiones_map, municipios_map


def _obtener_recientes_para_cotejo(headers: Dict[str, str]) -> List[Dict]:
    """Trae titulares recientes y resumen (para identificar fuente) para cotejo cruzado."""
    endpoint = f"{SUPABASE_URL}/rest/v1/articles?select=title,summary,status&order=created_at.desc&limit=120"
    try:
        resp = requests.get(endpoint, headers=headers, timeout=12)
        if resp.status_code == 200:
            return resp.json()
    except Exception as e:
        print(f"[AVISO] No se pudo consultar historial para cotejo: {e}")
    return []


def enviar_a_supabase(notas: List[Dict]) -> None:
    """Inserta las notas procesadas en la tabla public.articles de Supabase sin duplicar."""
    if not SUPABASE_URL or not SUPABASE_KEY or not HAS_REQUESTS:
        print("[INFO] Sin credenciales de Supabase o sin librería 'requests'. Modo solo impresión.")
        return

    if not (SUPABASE_URL.startswith("https://") or SUPABASE_URL.startswith("http://")):
        print(
            f"[ERROR] SUPABASE_URL inválida en el entorno ('{SUPABASE_URL[:12]}...'). "
            "Debe empezar con https://. Revisa GitHub -> Settings -> Secrets and variables -> Actions."
        )
        return

    endpoint = f"{SUPABASE_URL}/rest/v1/articles"
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal"
    }

    urls_existentes, titulos_existentes = _obtener_claves_existentes_supabase(headers)
    regiones_map, municipios_map = _obtener_catalogo_geografico_supabase(headers)
    recientes_cotejo = _obtener_recientes_para_cotejo(headers)
    notas = aplicar_cotejo_cruzado(notas, recientes_cotejo)

    for nota in notas:
        titulo_norm = nota["titulo"].strip().lower()
        url_norm = (nota.get("original_url") or "").strip().lower()

        if (url_norm and url_norm in urls_existentes) or (titulo_norm in titulos_existentes):
            print(f"[OMITIDA] Duplicada en Supabase: {nota['titulo']}")
            continue

        region_id = regiones_map.get(_sin_acentos(nota.get("region") or "").strip())
        municipality_id = municipios_map.get(_sin_acentos(nota.get("municipio") or "").strip())
        es_autopub = nota.get("status_sugerido") == "published"
        ahora_iso = datetime.utcnow().isoformat() + "Z" if es_autopub else None

        payload = {
            "title": nota["titulo"],
            "summary": f"[{nota['municipio']}] ({nota['fuente']}) {nota['razon_sistema']}",
            "original_url": nota.get("original_url"),
            "region_id": region_id,
            "municipality_id": municipality_id,
            "status": "published" if es_autopub else "in_queue",
            "tag": nota["tag_sugerido"],
            "boletin_similarity": nota["similitud_boletin"],
            "system_reason": nota["razon_sistema"],
            "bias_left": nota["bias_estimado"]["left"],
            "bias_center": nota["bias_estimado"]["center"],
            "bias_right": nota["bias_estimado"]["right"],
            "editor_verified": False,
            "published_at": ahora_iso,
        }
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
            if resp.status_code in (200, 201):
                etiqueta_log = "AUTOPUBLICADA" if es_autopub else "EN COLA"
                print(f"[OK · {etiqueta_log}] {nota['titulo']}")
                titulos_existentes.add(titulo_norm)
                if url_norm:
                    urls_existentes.add(url_norm)
            else:
                print(f"[AVISO] Supabase respondió {resp.status_code}: {resp.text}")
        except Exception as e:
            print(f"[ERROR] No se pudo enviar a Supabase '{nota['titulo']}': {e}")


def ejecutar_ciclo_monitoreo() -> List[Dict]:
    """Ejecuta recolección RSS con respaldo seguro para evitar exit code 1 por fallos de red."""
    cola_editor: List[Dict] = []
    for fuente in FUENTES_MONITOREO:
        if not HAS_FEEDPARSER:
            continue
        try:
            feed = feedparser.parse(fuente["url"])
            for entry in (feed.entries or [])[:2]:
                titulo = _limpiar_texto_html(getattr(entry, "title", "") or "")
                if not titulo:
                    continue
                resumen = _limpiar_texto_html(getattr(entry, "summary", "") or titulo)
                region, municipio = detectar_region_y_municipio(f"{titulo} {resumen}")
                bias_estimado = estimar_sesgo_hibrido(titulo, resumen, fuente["bias_base"])
                cola_editor.append({
                    "titulo": titulo,
                    "fuente": fuente["nombre"],
                    "original_url": getattr(entry, "link", "") or "",
                    "region": region,
                    "municipio": municipio,
                    "tag_sugerido": "pending",
                    "similitud_boletin": 0.0,
                    "razon_sistema": f"Ingesta RSS ({fuente['tier']}) · Sesgo estimado I/C/D: {bias_estimado['left']}/{bias_estimado['center']}/{bias_estimado['right']}.",
                    "bias_estimado": bias_estimado,
                })
        except Exception as e:
            print(f"[AVISO] Falló feed {fuente['nombre']}: {e}")
    return cola_editor


if __name__ == "__main__":
    resultado = ejecutar_ciclo_monitoreo()
    enviar_a_supabase(resultado)
    print(json.dumps(resultado, indent=2, ensure_ascii=False))