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
from typing import Dict, List, Optional, Set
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
    "Centro": ["zacatecas", "guadalupe", "morelos", "vetagrande", "trancoso", "pánuco", "panuco"],
    "Fresnillo": ["fresnillo", "calera", "valparaíso", "valparaiso", "sain alto", "enrique estrada"],
    "Semidesierto": ["mazapil", "concepción del oro", "concepcion del oro", "melchor ocampo", "el salvador"],
    "Cañones": ["jerez", "tlaltenango", "jalpa", "nochistlán", "nochistlan", "juchipila", "villanueva"],
    "Sureste": ["río grande", "rio grande", "sombrerete", "miguel auza", "juan aldama", "loreto", "pinos"]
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


def _limpiar_texto_html(texto: str) -> str:
    """Elimina etiquetas HTML básicas y normaliza espacios."""
    sin_tags = re.sub(r"<[^>]+>", " ", texto or "")
    return " ".join(unescape(sin_tags).split())


# ==============================================================================
# 2. FUNCIONES DE ANÁLISIS (BOLETÍN OFICIAL, REGIÓN E IA)
# ==============================================================================

def detectar_region_y_municipio(texto: str) -> tuple[str, str]:
    """Identifica el municipio y región mencionados en el titular o resumen."""
    texto_limpio = texto.lower()
    for region, municipios in REGIONES_ZACATECAS.items():
        for mun in municipios:
            # Búsqueda de palabra completa para evitar falsos positivos
            if re.search(rf"\b{re.escape(mun)}\b", texto_limpio):
                return region, mun.title()
    return "Centro", "Zacatecas"  # Valor por defecto si es nota estatal


def calcular_similitud_boletin(texto_nota: str, boletines_oficiales: List[str]) -> float:
    """
    Compara el texto de la nota contra los comunicados oficiales recientes.
    Devuelve un porcentaje de similitud (0.0 a 1.0).
    Si es >= 0.75 (75%), se sugiere la etiqueta 'Boletín Oficial (Copy-Paste)'.
    """
    mejor_similitud = 0.0
    nota_norm = " ".join(texto_nota.lower().split())

    for boletin in boletines_oficiales:
        bol_norm = " ".join(boletin.lower().split())
        ratio = SequenceMatcher(None, nota_norm, bol_norm).ratio()
        if ratio > mejor_similitud:
            mejor_similitud = ratio

    return round(mejor_similitud, 2)


def evaluar_alerta_editorial(nota: Dict, boletines_oficiales: List[str]) -> Dict:
    """
    Ejecuta las reglas automáticas antes de enviar la nota al Panel del Editor.
    En producción, aquí también se puede llamar a una API de IA (ej. Gemini)
    para resumen y análisis de sesgo semántico.
    """
    texto_completo = f"{nota['titulo']} {nota['resumen']}"
    region, municipio = detectar_region_y_municipio(texto_completo)
    similitud_boletin = calcular_similitud_boletin(nota["resumen"], boletines_oficiales)

    # Determinar etiqueta sugerida para el editor humano
    if similitud_boletin >= 0.75:
        tag_sugerido = "boletin"
        razon = f"Coincidencia del {int(similitud_boletin * 100)}% con un comunicado oficial reciente."
    elif "ia" in nota.get("senales_visuales", []) or "generada" in texto_completo.lower():
        tag_sugerido = "ai"
        razon = "Se detectaron indicios de contenido generado con IA. Requiere revisión humana."
    else:
        tag_sugerido = "pending"
        razon = "Nota nueva lista para contraste editorial en el Wire."

    return {
        "titulo": nota["titulo"],
        "fuente": nota["fuente"],
        "tier": nota["tier"],
        "region": region,
        "municipio": municipio,
        "fecha_ingesta": datetime.now().isoformat(),
        "tag_sugerido": tag_sugerido,
        "similitud_boletin": similitud_boletin,
        "razon_sistema": razon,
        "bias_estimado": nota["bias_base"],
        "original_url": nota.get("link") or None,
        "requiere_aprobacion_editor": True  # Regla clave de ZacWire
    }


# ==============================================================================
# 3. RECOLECCIÓN (RSS REAL O DATOS DE SIMULACIÓN)
# ==============================================================================

def obtener_noticias_rss(url: str, limite: int = 5) -> List[Dict]:
    """Lee un feed RSS real usando feedparser (con requests + timeout) y manejo de errores."""
    if not HAS_FEEDPARSER:
        print("[INFO] feedparser no instalado; omitiendo RSS.")
        return []
    try:
        if HAS_REQUESTS:
            resp = requests.get(
                url,
                timeout=12,
                headers={"User-Agent": "ZacWireMonitor/1.0 (+https://zacwire.mx)"}
            )
            resp.raise_for_status()
            feed = feedparser.parse(resp.text)
        else:
            feed = feedparser.parse(url)

        resultados = []
        for entry in (feed.entries or [])[:limite]:
            titulo = _limpiar_texto_html(entry.get("title", "Sin título"))
            resumen = _limpiar_texto_html(entry.get("summary", entry.get("description", "")))
            link = (entry.get("link") or "").strip()
            if titulo:
                resultados.append({
                    "titulo": titulo[:240],
                    "resumen": resumen[:600] or titulo,
                    "link": link
                })
        return resultados
    except Exception as e:
        print(f"[ERROR] No se pudo leer el feed {url}: {e}")
        return []


def ejecutar_ciclo_monitoreo() -> List[Dict]:
    """Ejecuta un ciclo completo de ingesta RSS real (con respaldo demo) y análisis."""
    print("Iniciando ciclo de monitoreo ZacWire...")

    # Comunicados oficiales del día (obtenidos de vocería / ayuntamientos)
    boletines_oficiales_hoy = [
        (
            "El Gobierno del Estado de Zacatecas informa que se realizó la rehabilitación "
            "integral de la red hidráulica en la zona centro con una inversión conjunta "
            "para beneficiar a miles de familias zacatecanas."
        )
    ]

    notas_crudas: List[Dict] = []

    # 1. Recolectar desde feeds RSS configurados
    for fuente in FUENTES_MONITOREO:
        if fuente.get("tipo") != "rss" or not fuente.get("url"):
            continue
        entradas = obtener_noticias_rss(fuente["url"], limite=2)
        for entrada in entradas:
            notas_crudas.append({
                "titulo": entrada["titulo"],
                "resumen": entrada["resumen"],
                "link": entrada.get("link", ""),
                "fuente": fuente["nombre"],
                "tier": fuente["tier"],
                "bias_base": fuente["bias_base"]
            })

    # 2. Respaldo demo solo si ningún feed RSS devolvió notas
    if not notas_crudas:
        print("[AVISO] Sin entradas RSS en este ciclo; usando notas demo de respaldo.")
        notas_crudas = [
            {
                "titulo": "Rehabilitan red hidráulica en zona centro de Zacatecas",
                "resumen": (
                    "El Gobierno del Estado de Zacatecas informa que se realizó la rehabilitación "
                    "integral de la red hidráulica en la zona centro con una inversión conjunta "
                    "para beneficiar a miles de familias zacatecanas."
                ),
                "fuente": "Portal Capitalino",
                "tier": "Mediano Alcance",
                "bias_base": {"left": 40, "center": 50, "right": 10}
            },
            {
                "titulo": "Reportan afectaciones por lluvia en colonias de Fresnillo",
                "resumen": "Vecinos y páginas locales compartieron videos de encharcamientos en la zona norte de Fresnillo tras la tormenta.",
                "fuente": "Reporte Ciudadano Fresnillo (Facebook)",
                "tier": "Hiperlocal",
                "bias_base": {"left": 15, "center": 70, "right": 15}
            },
            {
                "titulo": "Viralizan fotografía de supuesta nevada en Pinos",
                "resumen": "En redes sociales circula una imagen generada que muestra la plaza principal cubierta de nieve.",
                "fuente": "Pinos Al Día (X)",
                "tier": "Hiperlocal",
                "bias_base": {"left": 10, "center": 80, "right": 10},
                "senales_visuales": ["ia"]
            }
        ]

    cola_editor = []
    vistas_en_ciclo: Set[str] = set()
    for nota in notas_crudas:
        clave = (nota.get("link") or nota["titulo"]).strip().lower()
        if clave in vistas_en_ciclo:
            continue
        vistas_en_ciclo.add(clave)
        try:
            procesada = evaluar_alerta_editorial(nota, boletines_oficiales_hoy)
            cola_editor.append(procesada)
        except Exception as e:
            print(f"[ERROR] Fallo al procesar nota '{nota.get('titulo')}': {e}")

    print(f"Ciclo completado: {len(cola_editor)} notas listas para la Cola del Editor.")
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

    for nota in notas:
        titulo_norm = nota["titulo"].strip().lower()
        url_norm = (nota.get("original_url") or "").strip().lower()

        if (url_norm and url_norm in urls_existentes) or (titulo_norm in titulos_existentes):
            print(f"[OMITIDA] Duplicada en Supabase: {nota['titulo']}")
            continue

        payload = {
            "title": nota["titulo"],
            "summary": f"[{nota['municipio']}] ({nota['fuente']}) {nota['razon_sistema']}",
            "original_url": nota.get("original_url"),
            "status": "in_queue",
            "tag": nota["tag_sugerido"],
            "boletin_similarity": nota["similitud_boletin"],
            "system_reason": nota["razon_sistema"],
            "bias_left": nota["bias_estimado"]["left"],
            "bias_center": nota["bias_estimado"]["center"],
            "bias_right": nota["bias_estimado"]["right"],
            "editor_verified": False
        }
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
            if resp.status_code in (200, 201):
                print(f"[OK] Insertada en Supabase: {nota['titulo']}")
                titulos_existentes.add(titulo_norm)
                if url_norm:
                    urls_existentes.add(url_norm)
            else:
                print(f"[AVISO] Supabase respondió {resp.status_code}: {resp.text}")
        except Exception as e:
            print(f"[ERROR] No se pudo enviar a Supabase '{nota['titulo']}': {e}")


if __name__ == "__main__":
    resultado = ejecutar_ciclo_monitoreo()
    enviar_a_supabase(resultado)
    # Imprimir el JSON como registro en los logs de GitHub Actions
    print(json.dumps(resultado, indent=2, ensure_ascii=False))