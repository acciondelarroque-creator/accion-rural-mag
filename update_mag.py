import json
import re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# Guarino separa la rueda de precios de los índices.
# Los precios se leen desde Históricos y los índices desde la pestaña histórica.
HISTORICAL_PRICES_URL = "https://www.grupoguarino.com.ar/historicos/?rmag_tab=pmag&rmag_fecha={}"
CURRENT_PRICES_URL = "https://www.grupoguarino.com.ar/precios-mag/"
INDEX_URL = "https://www.grupoguarino.com.ar/historicos/?rmag_tab=indices"
STATE_FILE = "mag_previous.json"
OUTPUT_FILE = "mag.json"
SOURCE_ID = "guarino-historicos-v13"

CATEGORIAS = {
    "novillos_431_460": "Novillos 431/460", "novillos_461_490": "Novillos 461/490", "novillos_491_520": "Novillos 491/520", "novillos_mas_520": "Novillos +520", "novillos_regulares": "Novillos regulares",
    "novillitos_300_350": "Novillitos 300/350", "novillitos_351_390": "Novillitos 351/390", "novillitos_391_430": "Novillitos 391/430", "novillitos_regulares": "Novillitos regulares",
    "vaquillonas_300_350": "Vaquillonas 300/350", "vaquillonas_351_390": "Vaquillonas 351/390", "vaquillonas_391_430": "Vaquillonas 391/430", "vaquillonas_regulares": "Vaquillonas regulares",
    "vacas_buenas_especiales": "Vacas (buenas a especiales)", "vacas_regulares": "Vacas regulares", "conserva_buena": "Vacas conserva buena", "conserva_inferior": "Vacas conserva inferior",
    "toros_buenos_especiales": "Toros (buenos a especiales)", "toros_regulares": "Toros regulares",
}


def numero_argentino(token):
    if token is None:
        return None
    token = str(token).strip().replace("$", "").replace(" ", "")
    if token in {"", "—", "-", "–"}:
        return None
    try:
        return float(token.replace(".", "").replace(",", "."))
    except ValueError:
        return None


def obtener_pagina(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; AccionRuralBot/3.0)",
        "Accept-Language": "es-AR,es;q=0.9,en;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Cache-Control": "no-cache, no-store, max-age=0",
        "Pragma": "no-cache",
    }
    r = requests.get(url, headers=headers, timeout=30)
    r.raise_for_status()
    if not r.text or len(r.text) < 500:
        raise RuntimeError(f"La página {url} devolvió una respuesta vacía o incompleta")
    return r.text


def fecha_es(texto):
    if not texto:
        return None
    texto = re.sub(r"\s+", " ", str(texto)).strip()
    meses = {
        "enero": "01", "febrero": "02", "marzo": "03", "abril": "04",
        "mayo": "05", "junio": "06", "julio": "07", "agosto": "08",
        "septiembre": "09", "setiembre": "09", "octubre": "10",
        "noviembre": "11", "diciembre": "12",
    }
    m = re.search(r"\b(\d{1,2})\s+de\s+([a-záéíóú]+)\s+(?:de\s+)?(\d{4})\b", texto, re.I)
    if m and m.group(2).lower() in meses:
        return f"{int(m.group(1)):02d}/{meses[m.group(2).lower()]}/{m.group(3)}"
    for patron in (r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"):
        m = re.search(patron, texto)
        if m:
            if len(m.group(1)) == 4:
                return f"{int(m.group(3)):02d}/{int(m.group(2)):02d}/{m.group(1)}"
            return f"{int(m.group(1)):02d}/{int(m.group(2)):02d}/{m.group(3)}"
    return None


def variacion(actual, anterior):
    if actual is None or anterior in (None, 0):
        return None
    return round((actual - anterior) / anterior * 100, 2)


def parsear_tabla(soup):
    filas = {}
    for table in soup.find_all("table"):
        headers = [x.get_text(" ", strip=True).lower() for x in table.find_all("th")]
        if not headers or "mín. corriente" not in " | ".join(headers) or "máximos" not in " | ".join(headers):
            continue
        for tr in table.find_all("tr"):
            cells = [x.get_text(" ", strip=True) for x in tr.find_all(["td", "th"])]
            if len(cells) < 5:
                continue
            nombre = cells[0].lower()
            clave = next((k for k, v in CATEGORIAS.items() if nombre == v.lower()), None)
            if clave:
                filas[clave] = {
                    "min_corriente": numero_argentino(cells[1]),
                    "max_corriente": numero_argentino(cells[2]),
                    "maximo": numero_argentino(cells[3]),
                    "kilos": numero_argentino(cells[4].replace("Kg.", "")),
                }
    if not filas:
        raise RuntimeError("No se encontró la tabla de precios MAG")
    return filas


def bloque_indice(texto, inicio, siguientes):
    pos = texto.lower().find(inicio.lower())
    if pos < 0:
        return ""
    resto = texto[pos + len(inicio):]
    posiciones = [resto.lower().find(x.lower()) for x in siguientes]
    posiciones = [p for p in posiciones if p >= 0]
    return resto[:min(posiciones)] if posiciones else resto


def extraer_indice(bloque):
    m = re.search(r"([\d.]+,\d{3})\s*([+-]?\d+(?:,\d+)?)%", bloque)
    if not m:
        return None, None, None, None
    valor = numero_argentino(m.group(1))
    cambio = float(m.group(2).replace(",", "."))
    dm = re.search(r"ÚLTIMO ÍNDICE OPERADO\s*[·.]?\s*(\d{2}/\d{2}/\d{4})", bloque, re.I)
    fecha = dm.group(1) if dm else None
    mm = re.search(r"Promedio Mensual Consolidado\s*([A-Za-záéíóú]+\s+\d{4})\s*:\s*([\d.]+,\d{3})\s*Variación:\s*([+-]?\d+(?:,\d+)?)%", bloque, re.I)
    mensual = {"mes": mm.group(1), "promedio": numero_argentino(mm.group(2)), "variacion": float(mm.group(3).replace(",", "."))} if mm else None
    return valor, cambio, fecha, mensual


def indices_desde_pagina(texto):
    etiquetas = ["INMAG - NOVILLO", "IGMAG - GENERAL", "ÍNDICE SUGERIDO ARRENDAMIENTOS RURALES"]
    bloques = {
        "inmag_novillo": bloque_indice(texto, etiquetas[0], etiquetas[1:]),
        "igmag_general": bloque_indice(texto, etiquetas[1], [etiquetas[2]]),
        "arrendamiento": bloque_indice(texto, etiquetas[2], []),
    }
    idx, changes, monthly = {}, {}, {}
    index_date = None
    for clave, bloque in bloques.items():
        valor, cambio, fecha, mensual = extraer_indice(bloque)
        if valor is None:
            raise RuntimeError(f"No se pudo extraer el índice {clave} desde Históricos de Guarino")
        idx[clave] = valor
        changes[clave] = cambio
        if fecha and index_date is None:
            index_date = fecha
        if mensual:
            monthly[clave] = mensual
    return idx, changes, monthly, index_date


def cargar_estado():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def obtener_indices(fecha_precios, estado):
    cache_url = INDEX_URL + "&accionrural_cache=" + str(int(datetime.now(timezone.utc).timestamp()))
    html = obtener_pagina(cache_url)
    texto = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    idx, changes, monthly, index_date = indices_desde_pagina(texto)

    # Si Guarino ya publicó los índices de la misma rueda, se usan.
    if index_date == fecha_precios:
        print(f"Índices actualizados: {index_date}")
        return idx, changes, monthly, index_date

    # Si todavía no publicó los índices de la rueda nueva, NO bloqueamos los precios.
    # Conservamos los últimos índices que ya estaban publicados en mag.json.
    previo = estado.get("indices")
    previo_changes = estado.get("indices_changes")
    previo_monthly = estado.get("indices_monthly")
    previo_date = estado.get("index_date")

    if previo:
        print(f"Índices todavía en {index_date}; se conservan los últimos índices publicados ({previo_date}).")
        return previo, previo_changes or {}, previo_monthly or monthly, previo_date

    # Primera ejecución sin estado previo: usamos lo que Guarino tenga disponible.
    print(f"Sin índices previos; se utilizan los índices disponibles de {index_date}.")
    return idx, changes, monthly, index_date


def main():
    estado = cargar_estado()
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            salida_anterior = json.load(f)
    except (OSError, json.JSONDecodeError):
        salida_anterior = {}

    # Argentina: el workflow corre a las 11:00 local.
    # Guarino puede publicar con demora la rueda del día, por eso buscamos
    # primero la fecha actual y, si todavía no está disponible, retrocedemos
    # hasta cinco días hábiles. Así nunca se rompe la actualización por una
    # demora de publicación.
    hoy_ar = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date()

    prices_html = None
    prices_soup = None
    prices_text = None
    prices_url = None
    fecha = None
    ultima_error = None
    filas = None

    # Primero usamos la página actual de Guarino, que publica la última rueda
    # realmente disponible. Esto evita depender de URLs históricas que pueden
    # devolver una rueda anterior aunque se solicite otra fecha.
    try:
        url_actual = CURRENT_PRICES_URL + "?accionrural_cache=" + str(int(datetime.now(timezone.utc).timestamp()))
        html_actual = obtener_pagina(url_actual)
        soup_actual = BeautifulSoup(html_actual, "html.parser")
        texto_actual = soup_actual.get_text(" ", strip=True)
        # Exigimos la fecha del encabezado de la rueda MAG. La página contiene otras fechas.
        m_fecha_mag = re.search(r"Precios(?: del)? MAG\s*[·—-]\s*(?:día\s*)?(\d{1,2}/\d{1,2}/\d{4})", texto_actual, re.I)
        if not m_fecha_mag:
            m_fecha_mag = re.search(r"Precios de hacienda del MAG\s*[—-]\s*(\d{1,2}) de ([a-záéíóú]+) de (\d{4})", texto_actual, re.I)
        if m_fecha_mag and m_fecha_mag.lastindex == 1:
            fecha_actual = m_fecha_mag.group(1)
        elif m_fecha_mag:
            meses = {"enero":"01","febrero":"02","marzo":"03","abril":"04","mayo":"05","junio":"06","julio":"07","agosto":"08","septiembre":"09","setiembre":"09","octubre":"10","noviembre":"11","diciembre":"12"}
            fecha_actual = f"{int(m_fecha_mag.group(1)):02d}/{meses[m_fecha_mag.group(2).lower()]}/{m_fecha_mag.group(3)}"
        else:
            raise RuntimeError("No se encontró el encabezado específico de la rueda MAG")
        if not fecha_actual:
            raise RuntimeError("Guarino no informó la fecha de la rueda actual")
        filas_actuales = parsear_tabla(soup_actual)
        # Nunca retroceder de rueda: si la página principal todavía muestra una
        # fecha anterior a la última rueda ya guardada, no reemplazamos datos nuevos.
        if salida_anterior.get("date") and datetime.strptime(fecha_actual, "%d/%m/%Y").date() < datetime.strptime(salida_anterior["date"], "%d/%m/%Y").date():
            raise RuntimeError(f"La página principal de Guarino muestra {fecha_actual}, anterior a la última rueda guardada {salida_anterior['date']}")
        prices_html = html_actual
        prices_soup = soup_actual
        prices_text = texto_actual
        prices_url = url_actual
        fecha = fecha_actual
        filas = filas_actuales
        print(f"Rueda MAG más reciente de Guarino: {fecha}")
    except Exception as exc:
        ultima_error = exc
        print(f"No se pudo leer la página actual de Guarino: {exc}")

    # Respaldo: si la página actual falla, intentamos las fechas históricas.
    if fecha is None:
        candidato = hoy_ar
        for retroceso in range(0, 6):
            if retroceso > 0:
                candidato = candidato - timedelta(days=1)
                while candidato.weekday() >= 5:
                    candidato = candidato - timedelta(days=1)
            fecha_iso = candidato.strftime("%Y-%m-%d")
            url_candidata = HISTORICAL_PRICES_URL.format(fecha_iso)
            try:
                html_candidata = obtener_pagina(url_candidata)
                soup_candidata = BeautifulSoup(html_candidata, "html.parser")
                texto_candidato = soup_candidata.get_text(" ", strip=True)
                fecha_candidata = fecha_es(texto_candidato) or fecha_es(html_candidata)
                if not fecha_candidata:
                    raise RuntimeError("sin fecha")
                filas_candidatas = parsear_tabla(soup_candidata)
                prices_html = html_candidata
                prices_soup = soup_candidata
                prices_text = texto_candidato
                prices_url = url_candidata
                fecha = fecha_candidata
                filas = filas_candidatas
                print(f"Rueda MAG seleccionada desde históricos: {fecha} ({url_candidata})")
                break
            except Exception as exc:
                ultima_error = exc
                print(f"No disponible histórico {fecha_iso}: {exc}")

    if fecha is None:
        raise RuntimeError(f"No se encontró una rueda MAG válida: {ultima_error}")
    m = re.search(r"(?:Entrada del día\s+)?([\d.]+)\s+(?:Entrada \\(cabezas\\)|Cabezas)", prices_text, re.I)
    cabezas = int(m.group(1).replace(".", "")) if m else None
    m = re.search(r"([\d.]+)\s+Camiones", prices_text, re.I)
    trucks = int(m.group(1).replace(".", "")) if m else None
    m = re.search(r"([\d.]+)\s+Cabezas semana", prices_text, re.I)
    week_heads = int(m.group(1).replace(".", "")) if m else None

    idx, idx_changes, idx_monthly, index_date = obtener_indices(fecha, estado)

    # La comparación debe mantenerse contra la rueda anterior aunque Guarino
    # publique la misma rueda varias veces durante el día.
    # Si la fecha encontrada es igual a la última fecha guardada en el estado,
    # usamos la referencia histórica; si es una rueda nueva, tomamos la última
    # rueda publicada que estaba en mag.json antes del cambio.
    if fecha == salida_anterior.get("date") and salida_anterior.get("comparison_date"):
        # Reejecución de la misma rueda: conservar SIEMPRE la base de comparación
        # original; nunca comparar una rueda consigo misma.
        baseline_date = salida_anterior.get("comparison_date")
        if estado.get("baseline_date") == baseline_date and estado.get("baseline_prices"):
            baseline_prices = estado.get("baseline_prices", {})
        elif estado.get("last_date") == baseline_date and estado.get("last_prices"):
            baseline_prices = estado.get("last_prices", {})
        else:
            raise RuntimeError(
                f"No se puede reconstruir la base de comparación {baseline_date}; "
                "se evita publicar variaciones falsas en cero."
            )
    elif fecha == estado.get("last_date") and estado.get("baseline_prices"):
        baseline_date = estado.get("baseline_date")
        baseline_prices = estado.get("baseline_prices", {})
    elif salida_anterior.get("date") and salida_anterior.get("prices"):
        baseline_date = salida_anterior.get("date")
        baseline_prices = salida_anterior.get("prices", {})
    elif estado.get("last_date") and estado.get("last_prices"):
        baseline_date = estado.get("last_date")
        baseline_prices = estado.get("last_prices", {})
    else:
        baseline_date = estado.get("date")
        baseline_prices = estado.get("prices", {})

    for k, fila in filas.items():
        anterior = baseline_prices.get(k, {}) if isinstance(baseline_prices.get(k, {}), dict) else {}
        fila["changes"] = {
            "min_corriente": variacion(fila["min_corriente"], anterior.get("min_corriente")),
            "max_corriente": variacion(fila["max_corriente"], anterior.get("max_corriente")),
            "maximo": variacion(fila["maximo"], anterior.get("maximo")),
        }

    datos = {
        "updated": datetime.now(timezone.utc).isoformat(),
        "source": "Guarino Producciones · Mercado Agroganadero de Cañuelas (MAG)",
        "url": prices_url,
        "index_url": INDEX_URL,
        "date": fecha,
        "index_date": index_date,
        "comparison_date": baseline_date,
        "heads": cabezas,
        "trucks": trucks,
        "week_heads": week_heads,
        "label": "Mín. Corriente / Máx. Corriente / Máximos",
        "categories": CATEGORIAS,
        "prices": filas,
        "indices": idx,
        "indices_changes": idx_changes,
        "indices_monthly": idx_monthly,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)

    if fecha != estado.get("last_date"):
        nuevo = {"source_id": SOURCE_ID, "baseline_date": baseline_date, "baseline_prices": baseline_prices, "last_date": fecha, "last_prices": filas, "indices": idx, "indices_changes": idx_changes, "indices_monthly": idx_monthly, "index_date": index_date}
    else:
        nuevo = {"source_id": SOURCE_ID, "baseline_date": estado.get("baseline_date", baseline_date), "baseline_prices": estado.get("baseline_prices", baseline_prices), "last_date": fecha, "last_prices": filas, "indices": idx, "indices_changes": idx_changes, "indices_monthly": idx_monthly, "index_date": index_date}

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(nuevo, f, ensure_ascii=False, indent=2)

    print(json.dumps(datos, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
