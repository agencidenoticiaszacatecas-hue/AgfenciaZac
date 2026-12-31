"""
ZacWire / Zacatecas Verifica - Scraper Audiovisual por Hashtags (Pulso Ciudadano)
---------------------------------------------------------------------------------
Monitorea publicaciones abiertas de redes sociales (TikTok, Instagram, X, Facebook
y YouTube) a partir de palabras clave y hashtags de Zacatecas.

Características:
  - Aplica filtro antispam para descartar ventas, promos e "inbox".
  - Clasifica automáticamente por Región y Municipio (sin depender de acentos).
  - Evita duplicados consultando las URLs y títulos recientes en Supabase.
  - Todo el contenido de redes entra SIEMPRE a 'in_queue' (revisión humana).

Variables de entorno (GitHub Secrets):
  - SUPABASE_URL          (URL del proyecto Supabase)
  - SUPABASE_KEY          (service_role key para insertar en la cola)
  - APIFY_TOKEN           (Opcional: token de Apify para TikTok/IG/X/FB)
  - APIFY_DATASET_ID      (Opcional: ID del último dataset de Apify)
  - YOUTUBE_API_KEY       (Opcional: API key gratuita de YouTube Data API v3)
"""

import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

# Antigüedad máxima permitida para reportes en redes sociales (72 horas)
MAX_ANTIGUEDAD_HORAS = 72
# ==============================================================================

DEFAULT_SUPABASE_URL = "https://ntozwirkbllttoxhfjld.supabase.co"


def _sanear_supabase_url(raw_url: str) -> str:
    if not raw_url:
        return DEFAULT_SUPABASE_URL
    primera = next((line.strip() for line in raw_url.splitlines() if line.strip()), "")
    limpia = primera.strip("[]()\"' ").rstrip("/")
    parsed = urlparse(limpia)
    if parsed.scheme in ("https", "http") and parsed.netloc.endswith(".supabase.co"):
        return f"{parsed.scheme}://{parsed.netloc}"
    return DEFAULT_SUPABASE_URL


SUPABASE_URL = _sanear_supabase_url(os.environ.get("SUPABASE_URL", ""))
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
APIFY_DATASET_ID = os.environ.get("APIFY_DATASET_ID", "").strip()
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
SOCIAL_RSS_FALLBACK = os.environ.get("SOCIAL_RSS_FALLBACK", "1").strip() == "1"

try:
    import feedparser
    HAS_FEEDPARSER = True
except ImportError:
    HAS_FEEDPARSER = False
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
        "tepechitlan", "tepetongo", "teul de gonzalez ortega",
        "el plateado de joaquin amaro", "trinidad garcia de la cadena"
    ],
    "Sureste": [
        "rio grande", "sombrerete", "miguel auza", "loreto", "pinos",
        "noria de angeles", "villa garcia", "villa gonzalez ortega", "villa hidalgo",
        "general panfilo natera", "panfilo natera"
    ],
}

# Búsquedas para YouTube Data API v3 (si configuras YOUTUBE_API_KEY)
YOUTUBE_QUERIES = [
    "bloqueo Zacatecas",
    "accidente carretera Zacatecas",
    "denuncia ciudadana Zacatecas",
    "Fresnillo noticias hoy",
]

# Palabras de venta/publicidad para descartar ruido de hashtags abiertos
PALABRAS_SPAM = (
    "inbox", "precio", "en venta", "se vende", "renta", "promo", "promoción",
    "envío a domicilio", "envio a domicilio", "whats", "whatsapp", "descuento",
    "liquidación", "liquidacion", "catálogo", "catalogo", "pedido", "disponible en tienda"
def _parsear_fecha_iso(valor: object) -> Optional[datetime]:
    """Convierte fechas ISO/epoch en datetime UTC para aplicar el filtro de 72h."""
    if not valor:
        return None
    try:
        if isinstance(valor, (int, float)):
            # Si viene en milisegundos (común en Apify/TikTok)
            ts = float(valor) / 1000.0 if float(valor) > 1e12 else float(valor)
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        texto = str(valor).strip()
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        dt = datetime.fromisoformat(texto)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _es_reciente(fecha_raw: object, max_horas: int = MAX_ANTIGUEDAD_HORAS) -> bool:
    """Devuelve True si el post/video tiene menos de max_horas (o si no reporta fecha)."""
    dt = _parsear_fecha_iso(fecha_raw)
    if dt is None:
        return True
    limite = datetime.now(timezone.utc) - timedelta(hours=max_horas)
    return dt >= limite


def obtener_posts_apify() -> List[Dict]:
    """Lee el último dataset JSON de un Actor de Apify configurado por hashtags."""
    if not APIFY_TOKEN or not APIFY_DATASET_ID or not HAS_REQUESTS:
        faltantes = [k for k, v in [("APIFY_TOKEN", APIFY_TOKEN), ("APIFY_DATASET_ID", APIFY_DATASET_ID)] if not v]
        print(f"[INFO] Apify omitido (faltan: {', '.join(faltantes) or 'requests'}).")
        return []

    url = f"https://api.apify.com/v2/datasets/{APIFY_DATASET_ID}/items?token={APIFY_TOKEN}&clean=true&limit=40"
    hallazgos: List[Dict] = []

    try:
        resp = requests.get(url, timeout=20)
        if resp.status_code != 200:
            print(f"[AVISO] Apify respondió {resp.status_code}: {resp.text[:200]}")
            return []

        items = resp.json() if isinstance(resp.json(), list) else []
        for item in items:
            # Campos comunes entre TikTok, Instagram, X y Facebook Scrapers de Apify
            texto = (
                item.get("text")
                or item.get("caption")
                or item.get("full_text")
                or item.get("title")
                or ""
            ).strip()
            video_url = (
                item.get("webVideoUrl")
                or item.get("url")
                or item.get("videoUrl")
                or item.get("postUrl")
                or ""
            ).strip()
            image_url = (
                item.get("displayUrl")
                or item.get("thumbnailUrl")
                or (item.get("videoMeta", {}) or {}).get("coverUrl")
                or ""
            ).strip()
            hashtag = (
                item.get("searchHashtag")
                or item.get("hashtag")
                or "Zacatecas"
            )
            autor = (
                (item.get("authorMeta", {}) or {}).get("name")
                or item.get("ownerUsername")
                or (item.get("user", {}) or {}).get("screen_name")
                or "Ciudadano / Red Social"
            )

            if not texto or not video_url:
                continue
            fecha_post = (
                item.get("timestamp")
                or item.get("createTimeISO")
                or item.get("createdAt")
                or item.get("date")
            )
            if not _es_reciente(fecha_post, MAX_ANTIGUEDAD_HORAS):
                print(f"[FILTRO 72H] Descartado post Apify antiguo: {texto[:50]}...")
                continue
            if es_spam_o_venta(texto):
                print(f"[SPAM DESCARTADO] {texto[:60]}...")
                continue

            titulo_corto = texto.replace("\n", " ").strip()
            if len(titulo_corto) > 130:
                titulo_corto = titulo_corto[:127].rstrip() + "..."

            region, municipio = detectar_region_y_municipio(texto)
            hallazgos.append({
                "title": titulo_corto,
                "summary": f"[{municipio}] Pulso ciudadano ({autor}): {texto[:240]}",
                "original_url": video_url,
                "video_url": video_url,
                "image_url": image_url or None,
                "region": region,
                "municipio": municipio,
                "system_reason": f"Pulso ciudadano · Hashtag #{hashtag} · Autor: {autor}. Requiere revisión humana.",
            })
    except Exception as e:
        print(f"[ERROR] Falló lectura de Apify: {e}")

    return hallazgos


def obtener_videos_youtube() -> List[Dict]:
    """Busca videos recientes en YouTube por palabras clave (opcional, cuota gratuita)."""
    if not YOUTUBE_API_KEY or not HAS_REQUESTS:
        print("[INFO] YOUTUBE_API_KEY no configurada. Omitiendo YouTube Data API.")
        return []

    hallazgos: List[Dict] = []
    for query in YOUTUBE_QUERIES:
        try:
            params = {
                "part": "snippet",
                "q": query,
                "type": "video",
                "order": "date",
                "maxResults": 5,
                "relevanceLanguage": "es",
                "regionCode": "MX",
                "key": YOUTUBE_API_KEY,
            }
            resp = requests.get("https://www.googleapis.com/youtube/v3/search", params=params, timeout=15)
            if resp.status_code != 200:
                print(f"[AVISO] YouTube API respondió {resp.status_code} para '{query}'")
                continue

            for item in (resp.json().get("items") or []):
                video_id = (item.get("id") or {}).get("videoId")
                snippet = item.get("snippet") or {}
                titulo = (snippet.get("title") or "").strip()
                desc = (snippet.get("description") or "").strip()
                canal = (snippet.get("channelTitle") or "YouTube").strip()
                thumb = ((snippet.get("thumbnails") or {}).get("high") or {}).get("url") or ""

                if not video_id or not titulo:
                    continue
                if not _es_reciente(snippet.get("publishedAt"), MAX_ANTIGUEDAD_HORAS):
                    continue
                if es_spam_o_venta(f"{titulo} {desc}"):
                    continue

                video_url = f"https://www.youtube.com/watch?v={video_id}"
                region, municipio = detectar_region_y_municipio(f"{titulo} {desc}")
                hallazgos.append({
                    "title": titulo,
                    "summary": f"[{municipio}] Reporte en video ({canal}): {desc[:200]}",
                    "original_url": video_url,
                    "video_url": video_url,
                    "image_url": thumb or None,
                    "region": region,
                    "municipio": municipio,
                    "system_reason": f"Pulso ciudadano · Búsqueda YouTube '{query}' · Canal: {canal}. Requiere revisión humana.",
                })
        except Exception as e:
            print(f"[ERROR] Falló búsqueda YouTube '{query}': {e}")

    return hallazgos


def obtener_feed_social_rss_respaldo() -> List[Dict]:
    """Respaldo gratuito vía Google News RSS para menciones abiertas de redes sociales en Zacatecas."""
    if not SOCIAL_RSS_FALLBACK or not HAS_FEEDPARSER:
        return []

    consultas = [
        ("YouTube", "https://news.google.com/rss/search?q=site:youtube.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419"),
        ("X / Twitter", "https://news.google.com/rss/search?q=(site:x.com+OR+site:twitter.com)+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419"),
        ("TikTok", "https://news.google.com/rss/search?q=site:tiktok.com+Zacatecas&hl=es-419&gl=MX&ceid=MX:es-419"),
    ]
    hallazgos: List[Dict] = []
    for red, url in consultas:
        try:
            feed = feedparser.parse(url)
            for entry in (feed.entries or [])[:4]:
                titulo = (getattr(entry, "title", "") or "").strip()
                enlace = (getattr(entry, "link", "") or "").strip()
                if not titulo or not enlace:
                    continue
                if es_spam_o_venta(titulo):
                    continue
                region, municipio = detectar_region_y_municipio(titulo)
                hallazgos.append({
                    "title": titulo[:130],
                    "summary": f"[{municipio}] Mención abierta en {red}: {titulo}",
                    "original_url": enlace,
                    "video_url": enlace,
                    "image_url": None,
                    "region": region,
                    "municipio": municipio,
                    "system_reason": f"Pulso ciudadano · Respaldo RSS {red}. Requiere revisión humana.",
                })
        except Exception as e:
            print(f"[AVISO] Falló respaldo RSS {red}: {e}")
    return hallazgos


# ==============================================================================
# 4. ENVÍO A SUPABASE (SIEMPRE EN COLA: status = 'in_queue')
# ==============================================================================

def _cargar_catalogos(headers: Dict[str, str]) -> Tuple[Dict[str, int], Dict[str, int], Set[str], Set[str]]:
    regiones_map: Dict[str, int] = {}
    municipios_map: Dict[str, int] = {}
    urls_existentes: Set[str] = set()
    titulos_existentes: Set[str] = set()

    try:
        r_reg = requests.get(f"{SUPABASE_URL}/rest/v1/regions?select=id,name", headers=headers, timeout=12)
        if r_reg.status_code == 200:
            for row in r_reg.json():
                regiones_map[_sin_acentos(row.get("name") or "").strip()] = row["id"]

        r_mun = requests.get(f"{SUPABASE_URL}/rest/v1/municipalities?select=id,name", headers=headers, timeout=12)
        if r_mun.status_code == 200:
            for row in r_mun.json():
                municipios_map[_sin_acentos(row.get("name") or "").strip()] = row["id"]

        r_art = requests.get(
            f"{SUPABASE_URL}/rest/v1/articles?select=title,original_url,video_url&order=created_at.desc&limit=250",
            headers=headers,
            timeout=15,
        )
        if r_art.status_code == 200:
            for row in r_art.json():
                if row.get("title"):
                    titulos_existentes.add(row["title"].strip().lower())
                if row.get("original_url"):
                    urls_existentes.add(row["original_url"].strip().lower())
                if row.get("video_url"):
                    urls_existentes.add(row["video_url"].strip().lower())
    except Exception as e:
        print(f"[AVISO] Error cargando catálogos de Supabase: {e}")

    return regiones_map, municipios_map, urls_existentes, titulos_existentes


def enviar_a_supabase(items: List[Dict]) -> None:
    if not items:
        print("[INFO] Sin nuevos reportes audiovisuales para enviar.")
        return

    if not SUPABASE_KEY or not HAS_REQUESTS:
        print("[INFO] Sin SUPABASE_KEY o librería requests. Imprimiendo en consola:")
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return

    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }
    regiones_map, municipios_map, urls_existentes, titulos_existentes = _cargar_catalogos(headers)
    endpoint = f"{SUPABASE_URL}/rest/v1/articles"
    insertados = 0
    omitidos = 0

    for item in items:
        url_norm = (item.get("video_url") or item.get("original_url") or "").strip().lower()
        titulo_norm = item["title"].strip().lower()

        if (url_norm and url_norm in urls_existentes) or (titulo_norm in titulos_existentes):
            omitidos += 1
            print(f"[OMITIDO] Duplicado en Supabase: {item['title'][:60]}")
            continue

        payload = {
            "title": item["title"],
            "summary": item["summary"],
            "original_url": item["original_url"],
            "video_url": item["video_url"],
            "image_url": item.get("image_url"),
            "region_id": regiones_map.get(_sin_acentos(item["region"]).strip()),
            "municipality_id": municipios_map.get(_sin_acentos(item["municipio"]).strip()),
            "status": "in_queue",      # Nunca autopublicar contenido de redes sociales
            "tag": "pending",
            "system_reason": item["system_reason"],
            "editor_verified": False,
        }

        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
            if resp.status_code in (200, 201):
                insertados += 1
                print(f"[OK · EN COLA VIDEO] {item['title'][:70]}")
                urls_existentes.add(url_norm)
                titulos_existentes.add(titulo_norm)
            else:
                print(f"[AVISO] Supabase respondió {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            print(f"[ERROR] No se pudo insertar '{item['title'][:50]}': {e}")
    print(f"[RESUMEN SUPABASE] Insertados: {insertados} · Omitidos/Duplicados: {omitidos}")


if __name__ == "__main__":
    reportes = obtener_posts_apify() + obtener_videos_youtube()
    if not reportes:
        reportes = obtener_feed_social_rss_respaldo()
    print(f"[RESUMEN] {len(reportes)} reporte(s) audiovisual(es) capturados tras filtro antispam.")
    enviar_a_supabase(reportes)