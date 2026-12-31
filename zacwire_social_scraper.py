# ... existing code ...
from datetime import datetime, timedelta, timezone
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

try:
    from email.utils import parsedate_to_datetime
    HAS_EMAIL_UTILS = True
except ImportError:
    HAS_EMAIL_UTILS = False

# Antigüedad máxima permitida para notas en el Wire (72 horas)
MAX_ANTIGUEDAD_HORAS = 72
# ... existing code ...
def _es_nota_vigente(entry: object, max_horas: int = MAX_ANTIGUEDAD_HORAS) -> bool:
    """Devuelve True si la entrada RSS tiene fecha dentro de las últimas max_horas (o si no trae fecha)."""
    fecha_dt: Optional[datetime] = None

    # 1. Intentar struct_time de feedparser
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed and len(parsed) >= 6:
            try:
                fecha_dt = datetime(*parsed[:6], tzinfo=timezone.utc)
                break
            except Exception:
                pass

    # 2. Respaldo con texto RFC 2822 / ISO
    if fecha_dt is None and HAS_EMAIL_UTILS:
        for attr in ("published", "updated"):
            raw = getattr(entry, attr, None)
            if raw:
                try:
                    dt = parsedate_to_datetime(str(raw))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    fecha_dt = dt.astimezone(timezone.utc)
                    break
                except Exception:
                    pass

    if fecha_dt is None:
        return True

    limite = datetime.now(timezone.utc) - timedelta(hours=max_horas)
    return fecha_dt >= limite


def ejecutar_ciclo_monitoreo() -> List[Dict]:
    """Ejecuta recolección RSS con respaldo seguro para evitar exit code 1 por fallos de red."""
    cola_editor: List[Dict] = []
    descartadas_antiguas = 0
    for fuente in FUENTES_MONITOREO:
        if not HAS_FEEDPARSER:
            continue
        try:
            feed = feedparser.parse(fuente["url"])
            for entry in (feed.entries or [])[:2]:
                if not _es_nota_vigente(entry, MAX_ANTIGUEDAD_HORAS):
                    descartadas_antiguas += 1
                    continue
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
    if descartadas_antiguas:
        print(f"[FILTRO 72H] Descartadas {descartadas_antiguas} nota(s) RSS por antigüedad mayor a {MAX_ANTIGUEDAD_HORAS}h.")
    return cola_editor
# ... existing code ...