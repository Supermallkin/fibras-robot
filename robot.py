#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Robot de fibras mexicanas.

Revisa los avisos y reportes que las fibras publican en BMV y BIVA (a traves del
banco de informacion de BIVA, que reune a las dos bolsas), los clasifica, los
resume con DeepSeek y deja archivos JSON en la carpeta data/ para que la app los lea.
Tambien arma el historial por trimestre, el calendario de pagos y el rendimiento real de 12 meses.

Sin la variable DEEPSEEK_API_KEY tambien funciona: solo que no genera resumenes.
"""
import datetime as dt
import html
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

BIVA = "https://www.biva.mx"
ALMACEN = BIVA + "/storage"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*"}

AQUI = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(AQUI, "data")
DIR_FIBRAS = os.path.join(DATA, "fibras")

LLAVE = os.environ.get("DEEPSEEK_API_KEY", "").strip()
MODELO = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
MAX_IA = int(os.environ.get("MAX_IA", "260"))          # tope de consultas a la IA por corrida
MINUTOS_MAX = int(os.environ.get("MINUTOS_MAX", "33")) # pasado este tiempo ya no se empiezan consultas nuevas
TRIMESTRES_HISTORIAL = int(os.environ.get("TRIMESTRES_HISTORIAL", "4"))   # trimestres por fibra (con el actual)
INICIO = time.time()
AVISOS_INICIALES = int(os.environ.get("AVISOS_INICIALES", "8"))
DIAS_INICIALES = int(os.environ.get("DIAS_INICIALES", "200"))
MAX_AVISOS_GUARDADOS = 60
SOLO = [c for c in os.environ.get("SOLO", "").upper().split(",") if c]  # para pruebas

CDMX = dt.timezone(dt.timedelta(hours=-6))
VERSION_FICHA = 3
VERSION_AVISOS = 2
usos_ia = 0
consumo = {"entrada": 0, "salida": 0}
errores = []

NOMBRES = {
    "DANHOS": "Fibra Danhos", "EDUCA": "Fibra Educa", "FCFE": "CFE Fibra E",
    "FEXI": "Fibra EXI", "FGAP": "Fibra GAP", "FHIPO": "FHipo",
    "FIBRAHD": "Fibra HD", "FIBRAMQ": "Fibra Macquarie", "FIBRAPL": "Fibra Prologis",
    "FIBRAUP": "Fibra Upsite", "FIDEAL": "Fibra E IDEAL", "FIEMEX": "Fiemex",
    "FIHO": "Fibra Hotel", "FINN": "Fibra Inn", "FMTY": "Fibra Mty",
    "FMX": "FIBRAeMX", "FNOVA": "Fibra Nova", "FORION": "Fibra Orión",
    "FPLUS": "Fibra Plus", "FSHOP": "Fibra Shop", "FSITES": "Fibra Sites",
    "FSOCIAL": "Fibra Social", "FUNO": "Fibra Uno", "FVIA": "Fibra Vía",
    "INFRAEX": "Fibra Infraex", "NEXT": "Fibra Next", "PALX": "Patria Lexington Fibra",
    "PLIFE": "Fibra Park Life", "SOMA": "Fibra Soma", "STORAGE": "Fibra Storage",
    "XFRA": "Xinfra Fibra E",
}


# ---------------------------------------------------------------- utilidades
def log(*a):
    print(*a, flush=True)


def bajar(url, intentos=3, espera=3, tope=None, timeout=60):
    ultimo = None
    for i in range(intentos):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(tope) if tope else r.read()
        except Exception as e:  # noqa
            ultimo = e
            time.sleep(espera * (i + 1))
    raise RuntimeError(f"no se pudo bajar {url}: {ultimo}")


def bajar_json(url, **kw):
    return json.loads(bajar(url, **kw).decode("utf-8", "replace"))


def leer(ruta, defecto):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return defecto


def guardar(ruta, obj):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    nuevo = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)
    try:
        with open(ruta, encoding="utf-8") as f:
            if f.read() == nuevo:
                return False
    except Exception:
        pass
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(nuevo)
    return True


def plano(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower()


def iso(ms):
    return dt.datetime.fromtimestamp(ms / 1000, CDMX).strftime("%Y-%m-%dT%H:%M")


# ---------------------------------------------------------------- emisoras
def cargar_emisoras():
    ruta = os.path.join(DATA, "emisoras.json")
    cache = leer(ruta, {})
    hoy = dt.datetime.now(CDMX).strftime("%Y-%m-%d")
    viejo = True
    if cache.get("actualizado"):
        d = (dt.date.fromisoformat(hoy) - dt.date.fromisoformat(cache["actualizado"])).days
        viejo = d >= 7
    if not viejo and cache.get("lista"):
        return cache["lista"]
    try:
        lista = []
        emp = bajar_json(f"{BIVA}/emisoras/empresas?size=500&page=0&tipoInstrumento=2")
        for x in emp["content"]:
            e = {"id": x["id"], "clave": x["clave"]}
            try:
                det = bajar_json(f"{BIVA}/emisoras/empresas/{x['id']}")
                e["bolsa"] = det.get("bolsa") or ""
                e["sitio"] = det.get("sitioWeb") or ""
                e["estatus"] = det.get("estatus") or ""
                em = bajar_json(f"{BIVA}/emisoras/empresas/{x['id']}/emisiones?size=50&page=0")
                series = [s for s in em.get("content", []) if s.get("idTipoInstrumento") == 2
                          or s.get("tipoEmision") == "equity"]
                if series:
                    s0 = series[0]
                    e["serie"] = s0.get("serie") or ""
                    e["tipo_valor"] = s0.get("claveTipoValor") or ""
                    e["cbfis"] = sum((s.get("titulosEnCirculacion") or 0) for s in series) or None
            except Exception as ex:  # noqa
                errores.append(f"detalle {x['clave']}: {ex}")
            tv = e.get("tipo_valor", "")
            e["tipo"] = {"CF": "Inmobiliaria", "FE": "Fibra E (energía)", "FF": "Fibra E (infraestructura)",
                         "FH": "Hipotecaria"}.get(tv, "Fibra")
            e["nombre"] = NOMBRES.get(x["clave"], "Fibra " + x["clave"].title())
            lista.append(e)
            time.sleep(0.3)
        lista.sort(key=lambda z: z["clave"])
        guardar(ruta, {"actualizado": hoy, "lista": lista})
        return lista
    except Exception as ex:  # noqa
        errores.append(f"lista de emisoras: {ex}")
        return cache.get("lista", [])


# ---------------------------------------------------------------- documentos
def url_archivo(u):
    u = (u or "").replace("{contexto_almacenaje}", ALMACEN)
    if u.startswith("/"):
        u = BIVA + u
    return urllib.parse.quote(u, safe=":/%?=&")


def normalizar(doc):
    """Convierte un registro del banco de informacion en algo mas comodo."""
    arch = {}
    for a in doc.get("archivos") or []:
        t = (a.get("fileType") or "").lower()
        u = a.get("url") or ""
        if "contexto_visor_xbrl" in u and "?" in u:
            # documentos nativos de BIVA: la liga es un visor con los archivos como parametros
            u = u.replace("{contexto_almacenaje}", ALMACEN)
            for par in u.split("?", 1)[1].split("&"):
                k, _, v = par.partition("=")
                tipo = {"documentPath": "pdf", "documentPathHtml": "html", "documentPathXbrl": "xbrl"}.get(k)
                if tipo and v and v != "null" and tipo not in arch:
                    arch[tipo] = url_archivo(v)
            continue
        if t and t not in arch and u:
            arch[t] = url_archivo(u)
    ms = doc.get("fechaPublicacion") or 0
    # Los documentos que llegan via CNBV traen la hora corrida 12 h; el nombre del
    # archivo trae la marca de tiempo correcta.
    todo = " ".join(arch.values())
    if "data-rs-cnbv" in todo:
        m = re.search(r"_(1[5-9]\d{11})\.(?:pdf|html)", todo)
        if m:
            ms = int(m.group(1))
    titulo = re.sub(r"\s+", " ", doc.get("tipoDocumento") or "").strip()
    titulo = re.sub(r"^Serie [\w,\- ]{1,20} - ", "", titulo)
    return {"id": doc.get("id"), "clave": doc.get("clave"), "ms": ms,
            "titulo": titulo, "archivos": arch}


def docs_de(clave, extra="", size=30):
    d = bajar_json(f"{BIVA}/emisoras/banco-informacion?size={size}&page=0&clave="
                   f"{urllib.parse.quote(clave)}{extra}")
    return [normalizar(x) for x in d.get("content", []) if x.get("clave") == clave]


REGLAS = [
    ("inusitados", ["movimientos inusitados", "unusual"]),
    ("recompra", ["recompra", "buyback"]),
    ("trimestral", ["informacion trimestral", "reporte trimestral", "resultados del", "resultados correspondientes",
                    "suplemento informativo", "resultados financieros", "trimestre", "quarter"]),
    ("anual", ["informacion anual", "reporte anual", "informe anual"]),
    ("distribucion", ["distribucion", "dividendo", "reembolso", "aviso de derechos", "avisos de derechos",
                      "pago de", "ejercicio de derechos"]),
    ("oferta", ["oferta publica", "follow", "suscripcion", "colocacion", "emision de cbfi", "puesta en circulacion",
                "aumento de capital", "prospecto", "folleto informativo", "oferta de intercambio", "opa ",
                "oferta subsecuente", "sobreasignacion", "oferta global", "oferta definitiva"]),
    ("adquisicion", ["adquisi", "adquiere", "compra de", "compraventa", "venta de", "desinversion", "enajenacion",
                     "aportacion", "portafolio", "fusion"]),
    ("deuda", ["credito", "bono", "financiamiento", "deuda", "amortizacion", "notas senior", "refinanci",
               "certificados bursatiles de largo plazo"]),
    ("asamblea", ["asamblea", "convocatoria", "acuerdos"]),
    ("calificacion", ["calificacion", "fitch", "moody", "hr ratings", "s&p", "verum"]),
    ("directivos", ["comite tecnico", "director", "nombramiento", "renuncia", "incorporacion al equipo"]),
]
NOMBRE_CATEGORIA = {
    "trimestral": "Resultados", "anual": "Informe anual", "distribucion": "Distribución",
    "oferta": "Oferta / emisión", "adquisicion": "Compra o venta", "deuda": "Deuda",
    "asamblea": "Asamblea", "calificacion": "Calificación", "directivos": "Directivos",
    "recompra": "Recompra", "inusitados": "Movimientos inusitados", "otro": "Aviso",
}
IMPORTANTES = {"trimestral", "distribucion", "oferta", "adquisicion"}
RUTINA = ["recompra", "auditor externo", "numero de adquirentes", "constancia trimestral",
          "avisos corporativos", "conferencia telefonica", "cartera de", "informacion mensual",
          "copia de titulo", "oficio de", "solicitud de actualizacion", "volumen de negociacion",
          "dejar sin efectos", "carta indeval", "opinion legal", "titulo depositado",
          "retransmision", "reenvio", "re-envio"]
INGLES = [" announces", " announce ", " reports ", " results for", " of the ", "quarterly report",
          " notice ", " informs ", " and the ", "replacement of", " earns ", " has earned",
          " completes ", " offering", " quarter ", " announcement", " acquires ", " update "]


def clasificar(titulo):
    t = " " + plano(titulo) + " "
    for cat, claves in REGLAS:
        if any(k in t for k in claves):
            return cat
    return "otro"


def es_ingles(titulo):
    t = " " + plano(titulo) + " "
    return any(k in t for k in INGLES)


def es_rutina(titulo):
    t = plano(titulo)
    return any(k in t for k in RUTINA)


def periodo_trimestral(titulo):
    """'Información trimestral 3-2026' -> (2026, 3, 0); '4D-2025' -> (2025, 4, 1)."""
    m = re.search(r"informaci.n trimestral\s+(\d)(D?)-(\d{4})", titulo, re.I)
    if not m:
        return None
    return (int(m.group(3)), int(m.group(1)), 1 if m.group(2) else 0)


# ---------------------------------------------------------------- texto
def texto_html(crudo):
    s = crudo.decode("utf-8", "replace")
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<(br|/p|/div|/tr|/h\d|/li)[^>]*>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(html.unescape(s))
    s = re.sub(r"<[^>]+>", " ", s)          # html que venia escapado dentro de xbrl
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def texto_pdf(crudo, max_pag=45):
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    try:
        r = PdfReader(io.BytesIO(crudo))
        partes = []
        for i, p in enumerate(r.pages):
            if i >= max_pag:
                break
            try:
                partes.append(p.extract_text() or "")
            except Exception:
                pass
        s = "\n".join(partes)
        s = re.sub(r"[ \t]+", " ", s)
        return re.sub(r"\n\s*\n+", "\n", s).strip()
    except Exception:
        return ""


def texto_de(doc, trimestral=False):
    a = doc["archivos"]
    orden = ["html", "xbrl", "pdf"] if trimestral else ["pdf", "xbrl", "html"]
    mejor = ""
    for t in orden:
        if t not in a:
            continue
        try:
            crudo = bajar(a[t], tope=40_000_000, timeout=120)
        except Exception as ex:  # noqa
            errores.append(f"archivo {doc['clave']} {doc['id']}: {ex}")
            continue
        s = texto_pdf(crudo) if t == "pdf" else texto_html(crudo)
        if len(s) > len(mejor):
            mejor = s
        if len(mejor) > 1500:
            break
    return mejor


def recorte_trimestral(s, tope=90_000):
    # En el formato de la CNBV el indice lista las secciones y luego viene el contenido;
    # lo jugoso esta en "[105000] Comentarios y Analisis de la Administracion".
    pos = [m.start() for m in re.finditer(r"\[105000\]", s)]
    if len(pos) >= 2:
        s = s[pos[1]:]
    return s[:tope]


# ---------------------------------------------------------------- IA
def puede_ia():
    """Hay llave, no se llego al tope de consultas y queda tiempo en esta corrida."""
    return bool(LLAVE) and usos_ia < MAX_IA and (time.time() - INICIO) < MINUTOS_MAX * 60


def ia(sistema, usuario, max_tokens=1200):
    """Devuelve un dict (JSON de la IA) o None."""
    global usos_ia
    if not puede_ia():
        return None
    usos_ia += 1
    cuerpo = json.dumps({
        "model": MODELO,
        "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": usuario}],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},     # sin "pensar": mas rapido, mas barato y no se corta el JSON
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    motivo = ""
    for intento in range(2):
        try:
            req = urllib.request.Request(
                "https://api.deepseek.com/chat/completions", data=cuerpo,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + LLAVE})
            with urllib.request.urlopen(req, timeout=240) as r:
                resp = json.loads(r.read().decode("utf-8"))
            u = resp.get("usage") or {}
            consumo["entrada"] += u.get("prompt_tokens", 0)
            consumo["salida"] += u.get("completion_tokens", 0)
            ch = resp["choices"][0]
            txt = (ch.get("message") or {}).get("content") or ""
            m = re.search(r"\{.*\}", txt, re.S)
            if not m:
                return _falla("respuesta vacia (%s)" % ch.get("finish_reason"))   # reintentar solo gastaria saldo
            try:
                return json.loads(m.group(0))
            except Exception:
                return _falla("JSON cortado (%s)" % ch.get("finish_reason"))
        except urllib.error.HTTPError as e:
            cod = e.code
            if cod in (401, 402):
                errores.append("DeepSeek rechazo la llave o no hay saldo (codigo %d)" % cod)
                usos_ia = MAX_IA   # no seguir intentando
                return None
            motivo = "codigo %d" % cod
            if cod == 400:
                try:
                    motivo += " " + e.read().decode("utf-8", "replace")[:160]
                except Exception:
                    pass
                return _falla(motivo)
            time.sleep(8 * (intento + 1))
        except Exception as ex:  # noqa
            motivo = type(ex).__name__ + " " + str(ex)[:80]
            time.sleep(8 * (intento + 1))
    return _falla(motivo)


def _falla(motivo):
    errores.append("IA: " + motivo)
    return None


SIS_AVISO = (
    "Eres un analista que resume avisos de fibras mexicanas (fideicomisos listados en BMV/BIVA) "
    "para un inversionista comun. Responde SOLO con JSON valido y en espanol de Mexico. "
    "Usa unicamente lo que dice el documento; si un dato no aparece, no lo inventes. "
    "Formato: {\"titular\": \"maximo 12 palabras, directo y con el dato clave, sin el nombre de la fibra; "
    "ej. 'Pagara $0.68 por CBFI el 9 de noviembre' o 'Lanza oferta de CBFIs por US$776 millones'\", "
    "\"resumen\": \"1 a 3 frases claras con lo esencial\", "
    "\"puntos\": [\"hasta 4 datos concretos: montos, fechas, monto por CBFI, fecha ex-derecho y de pago, "
    "precio de la oferta, propiedades, etc.\"], "
    "\"importancia\": \"alta|media|baja\", "
    "\"categoria\": \"trimestral|distribucion|oferta|adquisicion|deuda|asamblea|calificacion|directivos|otro\", "
    "\"distribucion\": null} "
    "Solo si el aviso anuncia un pago a los tenedores (distribucion, dividendo o reembolso de capital) llena "
    "\"distribucion\": {\"monto\": \"monto por certificado con moneda, ej. $0.6800\", "
    "\"monto_num\": 0.68, \"fecha_pago\": \"AAAA-MM-DD\", \"fecha_ex\": \"AAAA-MM-DD o null\", "
    "\"periodo\": \"a que periodo corresponde, ej. 3T26 o noviembre 2026\"}; en cualquier otro caso deja null. "
    "Importancia alta: pago de distribuciones, ofertas o emisiones de CBFIs (follow-on, suscripcion), "
    "compras o ventas relevantes de propiedades, fusiones, resultados trimestrales, ofertas de adquisicion. "
    "Baja: tramites rutinarios."
)

REGLAS_NUM = (
    "En \"num\" van los indicadores SOLO como numero, sin texto ni unidades, y null si no aparecen: "
    "porcentajes como 95.6; montos DEL TRIMESTRE (no acumulados del ano) en millones de la moneda en que reporta "
    "la fibra, ej. 8397.0; nav_por_cbfi y distribucion_por_cbfi en unidades de moneda por certificado; "
    "area_m2 en metros cuadrados completos, ej. 11100000; moneda = \"MXN\" o \"USD\". "
    "Usa las cifras del trimestre del reporte, no las del ano anterior que aparecen como comparativo. "
)
FORMATO_NUM = (
    "\"num\": {\"ocupacion_pct\": null, \"ltv_pct\": null, \"nav_por_cbfi\": null, \"distribucion_por_cbfi\": null, "
    "\"ingresos_mm\": null, \"noi_mm\": null, \"ffo_mm\": null, \"affo_mm\": null, \"area_m2\": null, "
    "\"propiedades\": null, \"moneda\": \"MXN\"}"
)

SIS_FICHA = (
    "Eres un analista de fibras mexicanas. Te doy el reporte trimestral oficial de una fibra. "
    "Extrae sus datos y responde SOLO con JSON valido, en espanol de Mexico. "
    "Usa unicamente cifras que aparezcan en el texto; si un dato no aparece pon null. No calcules ni estimes. "
    "En \"datos\" cada valor va como texto corto con su unidad tal como lo reporta la fibra (ej. \"95.2%\", "
    "\"11.1 millones de m2\", \"Ps. 7,420 millones\"). "
    "Formato: {\"periodo\": \"3T26\", \"en_corto\": \"UNA frase de maximo 25 palabras con lo mas importante del trimestre\", "
    "\"resumen\": \"3 a 5 frases: como le fue en el trimestre y que cambio\", "
    "\"puntos_clave\": [\"hasta 6 hechos importantes del trimestre\"], "
    "\"datos\": {\"ocupacion\": null, \"area_rentable\": null, \"propiedades\": null, "
    "\"ingresos\": null, \"noi\": null, \"margen_noi\": null, \"ffo\": null, \"affo\": null, "
    "\"distribucion_por_cbfi\": null, \"ltv\": null, \"deuda_total\": null, \"valor_propiedades\": null, "
    "\"nav_por_cbfi\": null, \"renta_promedio\": null, \"plazo_contratos\": null}, "
    + FORMATO_NUM + ", "
    "\"distribucion_num\": null, \"distribucion_frecuencia\": null, \"rendimiento_reportado\": null, "
    "\"otros\": [{\"nombre\": \"\", \"valor\": \"\"}]} "
    + REGLAS_NUM +
    "distribucion_num = el monto en pesos por CBFI de la distribucion del periodo, como numero (o null). "
    "distribucion_frecuencia = \"mensual\", \"trimestral\", \"semestral\" o \"anual\" (o null). "
    "rendimiento_reportado = el rendimiento por distribucion o dividend yield anual que la propia fibra "
    "reporta, como numero en porcentaje (ej. 11.3), o null si no lo menciona. "
    "En \"otros\" pon hasta 8 datos utiles que no quepan arriba (para fibras E o hipotecarias: "
    "aforo, trafico, cartera, morosidad, energia transmitida, etc.)."
)

SIS_HIST = (
    "Te doy un reporte trimestral ANTERIOR de una fibra mexicana; solo necesito sus indicadores para armar "
    "una serie historica. Responde SOLO con JSON valido: {\"periodo\": \"2T26\", " + FORMATO_NUM + "} "
    + REGLAS_NUM + "No inventes: si un dato no aparece en el texto, deja null."
)

LIMITES_NUM = {
    "ocupacion_pct": (0.1, 100), "ltv_pct": (0, 99), "nav_por_cbfi": (0.01, 1e6),
    "distribucion_por_cbfi": (0, 1e5), "ingresos_mm": (-1e7, 1e7), "noi_mm": (-1e7, 1e7),
    "ffo_mm": (-1e7, 1e7), "affo_mm": (-1e7, 1e7), "area_m2": (100, 1e9), "propiedades": (1, 1e6),
}


def limpiar_num(n):
    """Deja solo los numeros validos (y dentro de un rango razonable) que devolvio la IA."""
    if not isinstance(n, dict):
        return {}
    limpio = {}
    for k, (lo, hi) in LIMITES_NUM.items():
        v = n.get(k)
        if isinstance(v, str):
            v = v.replace(",", "").replace("%", "").strip()
        try:
            v = float(v)
        except Exception:
            continue
        if v != v or not (lo <= v <= hi):
            continue
        limpio[k] = round(v, 4)
    mon = str(n.get("moneda") or "").upper()
    if mon in ("MXN", "USD"):
        limpio["moneda"] = mon
    return limpio


# ---------------------------------------------------------------- avisos y fichas
def limpiar_dist(d):
    """Valida el bloque de distribucion que devuelve la IA."""
    if not isinstance(d, dict):
        return None
    fp = str(d.get("fecha_pago") or "")
    monto = str(d.get("monto") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", fp) and not monto:
        return None
    fe = str(d.get("fecha_ex") or "")
    try:
        num = float(d.get("monto_num")) if d.get("monto_num") not in (None, "") else None
    except Exception:
        num = None
    return {"monto": monto[:40], "monto_num": num,
            "fecha_pago": fp if re.match(r"^\d{4}-\d{2}-\d{2}$", fp) else None,
            "fecha_ex": fe if re.match(r"^\d{4}-\d{2}-\d{2}$", fe) else None,
            "periodo": str(d.get("periodo") or "").strip()[:30]}


def url_doc(doc):
    return doc["archivos"].get("pdf") or doc["archivos"].get("html") or doc["archivos"].get("xbrl") or ""


def hacer_aviso(doc, tipo_fibra, nombre):
    cat = clasificar(doc["titulo"])
    ingles = es_ingles(doc["titulo"])
    rutina = es_rutina(doc["titulo"]) or cat == "recompra"
    a = {
        "id": doc["id"], "fecha": iso(doc["ms"]), "ms": doc["ms"], "titulo": doc["titulo"],
        "categoria": cat, "importante": cat in IMPORTANTES and not ingles and not rutina,
        "resumen": "", "puntos": [], "ingles": ingles, "rutina": rutina,
        "url": url_doc(doc), "con_ia": False,
    }
    if ingles or rutina or not puede_ia():
        return a
    txt = texto_de(doc)
    if len(txt) < 200:
        return a
    r = ia(SIS_AVISO, f"Fibra: {nombre} ({doc['clave']}, {tipo_fibra})\nTitulo del aviso: {doc['titulo']}\n"
                      f"Fecha: {a['fecha']}\n\nDOCUMENTO:\n{txt[:26000]}", 1000)
    if r:
        a["titular"] = str(r.get("titular") or "").strip()[:140]
        a["distribucion"] = limpiar_dist(r.get("distribucion"))
        a["resumen"] = str(r.get("resumen") or "").strip()[:700]
        a["puntos"] = [str(p).strip()[:240] for p in (r.get("puntos") or []) if str(p).strip()][:4]
        if cat == "otro" and r.get("categoria") in NOMBRE_CATEGORIA:
            a["categoria"] = r["categoria"]
        imp = str(r.get("importancia") or "").lower()
        a["importante"] = (a["categoria"] in IMPORTANTES and imp != "baja") or imp == "alta"
        a["con_ia"] = True
    return a


def etiqueta_periodo(per):
    return f"{per[1]}T{str(per[0])[2:]}"


def hacer_ficha(doc, tipo_fibra, nombre):
    per = periodo_trimestral(doc["titulo"])
    f = {
        "doc_id": doc["id"], "fecha": iso(doc["ms"]),
        "periodo": (etiqueta_periodo(per) + (" (dictaminado)" if per[2] else "")) if per else "",
        "anio": per[0] if per else None, "trim": per[1] if per else None,
        "resumen": "", "puntos_clave": [], "datos": {}, "otros": [], "num": {},
        "url": url_doc(doc), "con_ia": False,
    }
    if not puede_ia():
        return f
    txt = recorte_trimestral(texto_de(doc, trimestral=True))
    if len(txt) < 800:
        return f
    r = ia(SIS_FICHA, f"Fibra: {nombre} ({doc['clave']}, tipo: {tipo_fibra})\n"
                      f"Documento: {doc['titulo']}\n\nREPORTE:\n{txt}", 3200)
    if r:
        f["en_corto"] = str(r.get("en_corto") or "").strip()[:240]
        try:
            rr = r.get("rendimiento_reportado")
            rr = float(str(rr).replace("%", "")) if rr not in (None, "") else None
            f["rendimiento_reportado"] = rr if rr and 0 < rr < 40 else None
        except Exception:
            f["rendimiento_reportado"] = None
        f["v"] = VERSION_FICHA
        f["resumen"] = str(r.get("resumen") or "").strip()[:1200]
        f["puntos_clave"] = [str(p).strip()[:260] for p in (r.get("puntos_clave") or []) if str(p).strip()][:6]
        datos = r.get("datos") or {}
        f["datos"] = {k: str(v).strip()[:80] for k, v in datos.items()
                      if v not in (None, "", "null") and isinstance(k, str)}
        f["otros"] = [{"nombre": str(o.get("nombre", "")).strip()[:60], "valor": str(o.get("valor", "")).strip()[:80]}
                      for o in (r.get("otros") or []) if isinstance(o, dict) and o.get("nombre") and o.get("valor")][:8]
        f["num"] = limpiar_num(r.get("num"))
        try:
            n = r.get("distribucion_num")
            f["distribucion_num"] = float(n) if n not in (None, "") else None
        except Exception:
            f["distribucion_num"] = None
        fr = str(r.get("distribucion_frecuencia") or "").lower()
        f["distribucion_frecuencia"] = fr if fr in ("mensual", "trimestral", "semestral", "anual") else None
        if r.get("periodo") and not f["periodo"]:
            f["periodo"] = str(r["periodo"])[:20]
        f["con_ia"] = True
    return f


SIS_COMPLETA = (
    "Te doy avisos ya resumidos de una fibra mexicana. Responde SOLO con JSON valido en espanol de Mexico: "
    "{\"avisos\": [{\"id\": 123, \"titular\": \"maximo 12 palabras, directo, con el dato clave, sin el nombre "
    "de la fibra\", \"distribucion\": null}]} "
    "Solo si el aviso anuncia un pago a los tenedores (distribucion, dividendo o reembolso) llena "
    "\"distribucion\": {\"monto\": \"monto por certificado con moneda\", \"monto_num\": 0.68, "
    "\"fecha_pago\": \"AAAA-MM-DD\", \"fecha_ex\": \"AAAA-MM-DD o null\", \"periodo\": \"ej. 3T26\"}. "
    "Usa solo datos presentes en el texto; si falta la fecha o el monto pon null en ese campo. "
    "Incluye todos los avisos que te doy, con su mismo id."
)


def completar_avisos(avisos, nombre):
    """Agrega titular y datos de distribucion a avisos resumidos con la version anterior. Una sola consulta."""
    faltan = [a for a in avisos if a.get("con_ia") and not a.get("titular")]
    if not faltan:
        return True
    if not puede_ia():
        return False
    lista = [{"id": a["id"], "fecha": a["fecha"][:10], "titulo": a["titulo"][:160],
              "resumen": a.get("resumen", ""), "puntos": a.get("puntos", [])} for a in faltan]
    r = ia(SIS_COMPLETA, "Fibra: " + nombre + "\nAVISOS:\n" + json.dumps(lista, ensure_ascii=False), 2500)
    if not r or not isinstance(r.get("avisos"), list):
        return False
    por_id = {}
    for x in r["avisos"]:
        if isinstance(x, dict):
            por_id[str(x.get("id"))] = x
    for a in faltan:
        x = por_id.get(str(a["id"]))
        if x:
            a["titular"] = str(x.get("titular") or "").strip()[:140]
            a["distribucion"] = limpiar_dist(x.get("distribucion"))
    return True


# ---------------------------------------------------------------- mercado (precio, historial y pagos)
def mercado(clave, serie):
    """Precio actual, precios semanales de 1 ano y distribuciones pagadas en 2 anos (Yahoo Finance)."""
    if not serie:
        return None
    sim = f"{clave}{serie.replace('-', '')}.MX"
    try:
        d = bajar_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{sim}?range=2y&interval=1wk&events=div",
                       intentos=2, espera=2, timeout=20)
        r = d["chart"]["result"][0]
        m = r["meta"]
        p = m.get("regularMarketPrice")
        if not p:
            return None
        sal = {"precio": {"valor": round(float(p), 2), "moneda": m.get("currency") or "MXN",
                          "fecha": iso((m.get("regularMarketTime") or 0) * 1000), "simbolo": sim},
               "precios": [], "pagos": []}
        ts = r.get("timestamp") or []
        cierres = (((r.get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
        limite = time.time() - 372 * 86400
        for t, c in zip(ts, cierres):
            if c is None or t < limite:
                continue
            sal["precios"].append([dt.datetime.fromtimestamp(t, CDMX).strftime("%Y-%m-%d"), round(float(c), 2)])
        div = ((r.get("events") or {}).get("dividends")) or {}
        for v in sorted(div.values(), key=lambda v: v.get("date", 0)):
            if v.get("amount"):
                sal["pagos"].append({"fecha": dt.datetime.fromtimestamp(v["date"], CDMX).strftime("%Y-%m-%d"),
                                     "monto": round(float(v["amount"]), 6)})
        return sal
    except Exception:
        return None


def derivados(fib, e):
    """Calcula lo que depende de varios datos: rendimiento, valor de mercado, cambios y tendencias."""
    pr = fib.get("precio")
    ficha = fib.get("ficha") or {}
    hoy = dt.datetime.now(CDMX).date()
    hace_un_ano = (hoy - dt.timedelta(days=365)).isoformat()
    pagos12 = [p for p in fib.get("pagos") or [] if p["fecha"] >= hace_un_ano]
    suma12 = round(sum(p["monto"] for p in pagos12), 4)
    rend = None
    if pr and pr.get("valor") and suma12 > 0 and suma12 < pr["valor"] * 0.4:
        rend = {"pct": round(suma12 / pr["valor"] * 100, 2), "base": "12m", "suma_12m": suma12,
                "pagos_12m": len(pagos12),
                "nota": "Distribuciones pagadas en los últimos 12 meses entre el precio actual"}
    elif ficha.get("rendimiento_reportado"):
        rend = {"pct": round(ficha["rendimiento_reportado"], 2), "base": "reportado",
                "nota": "Reportado por la fibra en su informe " + (ficha.get("periodo") or "")}
    elif pr and pr.get("valor") and ficha.get("distribucion_num") and ficha.get("distribucion_frecuencia"):
        veces = {"mensual": 12, "trimestral": 4, "semestral": 2, "anual": 1}[ficha["distribucion_frecuencia"]]
        anual = ficha["distribucion_num"] * veces
        if 0 < anual < pr["valor"] * 0.4:
            rend = {"pct": round(anual / pr["valor"] * 100, 2), "base": "estimado", "suma_12m": round(anual, 4),
                    "nota": "Estimado: última distribución anualizada entre el precio actual"}
    fib["rendimiento"] = rend
    fib["capitalizacion"] = round(pr["valor"] * e["cbfis"]) if pr and pr.get("valor") and e.get("cbfis") else None

    pre = fib.get("precios") or []
    fib["var_1a"] = round((pre[-1][1] / pre[0][1] - 1) * 100, 1) if len(pre) > 20 and pre[0][1] else None

    # descuento (-) o premio (+) del precio contra el valor neto por certificado
    num = ficha.get("num") or {}
    desc = None
    if pr and pr.get("valor") and num.get("nav_por_cbfi") and num.get("moneda", "MXN") == "MXN":
        desc = round((pr["valor"] / num["nav_por_cbfi"] - 1) * 100, 1)
        if abs(desc) > 85:
            desc = None           # casi seguro un error de unidades
    fib["desc_nav"] = desc

    # tendencia: cambio contra el trimestre anterior del historial
    hist = sorted(fib.get("historial") or [], key=lambda h: (h["anio"], h["trim"]))
    tend = {}
    if len(hist) >= 2:
        a, b = hist[-2].get("num") or {}, hist[-1].get("num") or {}
        for k in ("ocupacion_pct", "ltv_pct"):
            if k in a and k in b and abs(b[k] - a[k]) < 30:
                tend[k] = round(b[k] - a[k], 2)
        for k in ("nav_por_cbfi", "distribucion_por_cbfi", "noi_mm", "ffo_mm", "ingresos_mm"):
            if k in a and k in b and a[k] and a.get("moneda") == b.get("moneda"):
                cambio = (b[k] / a[k] - 1) * 100
                if abs(cambio) < 300:
                    tend[k] = round(cambio, 1)
        tend["contra"] = hist[-2]["periodo"]
    fib["tendencia"] = tend
    return fib


def poner_en_historial(fib, ficha):
    """Guarda (o actualiza) en el historial los indicadores del trimestre de esta ficha."""
    if not ficha.get("anio") or not ficha.get("num"):
        return
    hist = [h for h in fib.get("historial") or [] if (h["anio"], h["trim"]) != (ficha["anio"], ficha["trim"])]
    hist.append({"anio": ficha["anio"], "trim": ficha["trim"],
                 "periodo": etiqueta_periodo((ficha["anio"], ficha["trim"])), "num": ficha["num"],
                 "doc_id": ficha.get("doc_id"), "url": ficha.get("url", "")})
    fib["historial"] = sorted(hist, key=lambda h: (h["anio"], h["trim"]))[-12:]


def completar_historial(fib, e, trim_docs):
    """Lee reportes de trimestres anteriores (solo indicadores) hasta tener TRIMESTRES_HISTORIAL puntos."""
    ficha = fib.get("ficha") or {}
    if not ficha.get("anio") or not trim_docs:
        return 0
    por_periodo = {}
    for d in trim_docs:
        per = periodo_trimestral(d["titulo"])
        if per and (per[:2] not in por_periodo or d["ms"] > por_periodo[per[:2]]["ms"]):
            por_periodo[per[:2]] = d
    actual = (ficha["anio"], ficha["trim"])
    anteriores = sorted([p for p in por_periodo if p < actual], reverse=True)[:max(0, TRIMESTRES_HISTORIAL - 1)]
    ya = {(h["anio"], h["trim"]) for h in fib.get("historial") or []}
    intentos = fib.setdefault("hist_intentos", {})
    hechos = 0
    for per in anteriores:
        etq = etiqueta_periodo(per)
        if per in ya or intentos.get(etq, 0) >= 2:
            continue
        if not puede_ia():
            break
        doc = por_periodo[per]
        txt = recorte_trimestral(texto_de(doc, trimestral=True), 60_000)
        if len(txt) < 800:
            intentos[etq] = intentos.get(etq, 0) + 1
            continue
        r = ia(SIS_HIST, f"Fibra: {e['nombre']} ({e['clave']}, tipo: {e['tipo']})\n"
                         f"Documento: {doc['titulo']}\n\nREPORTE:\n{txt}", 500)
        num = limpiar_num((r or {}).get("num"))
        if not r:
            intentos[etq] = intentos.get(etq, 0) + 1
            continue
        hist = fib.get("historial") or []
        hist.append({"anio": per[0], "trim": per[1], "periodo": etq, "num": num,
                     "doc_id": doc["id"], "url": url_doc(doc)})
        fib["historial"] = sorted(hist, key=lambda h: (h["anio"], h["trim"]))[-12:]
        hechos += 1
    return hechos


# ---------------------------------------------------------------- proceso por fibra
def periodo_de_ficha(ficha):
    if ficha.get("anio"):
        return (ficha["anio"], ficha["trim"])
    m = re.match(r"(\d)T(\d{2})", ficha.get("periodo") or "")
    return (2000 + int(m.group(2)), int(m.group(1))) if m else None


def procesar(e, vistos):
    clave = e["clave"]
    ruta = os.path.join(DIR_FIBRAS, clave + ".json")
    fib = leer(ruta, {})
    primera = not fib
    avisos = fib.get("avisos", [])
    ids = {a["id"] for a in avisos}
    nuevos_avisos = []

    docs = docs_de(clave)
    ahora_ms = time.time() * 1000
    pendientes = [d for d in docs if d["id"] not in vistos and d["id"] not in ids
                  and not periodo_trimestral(d["titulo"])
                  and "constancia trimestral" not in plano(d["titulo"])]
    if primera:
        recientes = [d for d in pendientes if ahora_ms - d["ms"] < DIAS_INICIALES * 86400_000]
        # en la primera vuelta no gastamos IA en lo rutinario ni en duplicados en ingles
        utiles = [d for d in recientes if not es_ingles(d["titulo"]) and not es_rutina(d["titulo"])
                  and clasificar(d["titulo"]) not in ("anual", "recompra")]
        elegidos = sorted(utiles, key=lambda d: -d["ms"])[:AVISOS_INICIALES]
        for d in pendientes:
            if d not in elegidos:
                vistos.add(d["id"])
        pendientes = elegidos
    for d in sorted(pendientes, key=lambda d: d["ms"]):
        a = hacer_aviso(d, e["tipo"], e["nombre"])
        if LLAVE and not a["con_ia"] and not a["ingles"] and not a["rutina"] and not puede_ia():
            continue   # se acabo el tope o el tiempo de IA: queda pendiente para la siguiente corrida
        avisos.append(a)
        vistos.add(d["id"])
        nuevos_avisos.append(a)

    # reporte trimestral mas reciente
    ficha = fib.get("ficha") or {}
    try:
        trim = [d for d in docs_de(clave, "&tipoInformacion=17", 20) if periodo_trimestral(d["titulo"])]
    except Exception as ex:  # noqa
        if "404" not in str(ex):
            errores.append(f"trimestrales {clave}: {ex}")
        trim = []
    if trim:
        mejor = max(trim, key=lambda d: (periodo_trimestral(d["titulo"])[:2], d["ms"]))
        cambio = mejor["id"] != ficha.get("doc_id")
        intentos = 0 if cambio else int(ficha.get("intentos", 0))
        vieja = ficha.get("con_ia") and ficha.get("v") != VERSION_FICHA
        if vieja:
            intentos = int(ficha.get("intentos_v", 0))
        falta_ia = LLAVE and (not ficha.get("con_ia") or vieja) and intentos < 3
        if cambio or falta_ia:
            nueva = hacer_ficha(mejor, e["tipo"], e["nombre"])
            if not nueva["con_ia"]:
                nueva["intentos"] = intentos + (1 if LLAVE else 0)
                if not cambio:
                    ficha["intentos_v" if vieja else "intentos"] = nueva["intentos"]
            if nueva["con_ia"] or not ficha or cambio:
                # solo es noticia si es un trimestre nuevo; un reenvio del mismo trimestre se actualiza en silencio
                trimestre_nuevo = periodo_de_ficha(nueva) != periodo_de_ficha(ficha)
                if cambio and trimestre_nuevo and not primera:
                    nuevos_avisos.append({
                        "id": mejor["id"], "fecha": nueva["fecha"], "ms": mejor["ms"],
                        "titulo": "Reporte trimestral " + nueva["periodo"], "categoria": "trimestral",
                        "titular": (nueva.get("en_corto") or ("Publicó su reporte del " + nueva["periodo"]))[:140],
                        "importante": True, "resumen": nueva["resumen"], "puntos": nueva["puntos_clave"][:4],
                        "ingles": False, "rutina": False, "url": nueva["url"], "con_ia": nueva["con_ia"]})
                    avisos.append(nuevos_avisos[-1])
                if cambio and not nueva["con_ia"] and ficha.get("con_ia") and not trimestre_nuevo:
                    pass          # reenvio que aun no se pudo leer: se conserva la ficha buena
                else:
                    ficha = nueva
    if ficha.get("con_ia") and not ficha.get("anio"):
        per = periodo_de_ficha(ficha)
        if per:
            ficha["anio"], ficha["trim"] = per
    # si el aviso del reporte se creo antes de poder leerlo, se completa cuando la ficha ya tiene resumen
    if ficha.get("con_ia"):
        for a in avisos:
            if a["id"] == ficha.get("doc_id") and a.get("categoria") == "trimestral" and not a.get("con_ia"):
                a.update({"resumen": ficha.get("resumen", ""), "puntos": (ficha.get("puntos_clave") or [])[:4],
                          "titular": (ficha.get("en_corto") or a.get("titular") or "")[:140], "con_ia": True})

    for a in avisos:
        if "rutina" not in a:
            a["rutina"] = es_rutina(a["titulo"]) or a["categoria"] == "recompra"
        if a["rutina"]:
            a["importante"] = False
    # un "Reporte trimestral" generado por un simple reenvio no es noticia
    reenvios = [b["ms"] for b in avisos if re.search(r"retransmisi|reenvi|re-envi", plano(b["titulo"]))]
    for a in avisos:
        if a["titulo"].startswith("Reporte trimestral ") and any(abs(a["ms"] - m) < 6 * 3600_000 for m in reenvios):
            a["rutina"], a["importante"] = True, False
    avisos = sorted({a["id"]: a for a in avisos}.values(), key=lambda a: -a["ms"])[:MAX_AVISOS_GUARDADOS]

    if fib.get("v_avisos") != VERSION_AVISOS:
        if completar_avisos(avisos, e["nombre"]) or not LLAVE:
            fib["v_avisos"] = VERSION_AVISOS

    # ultima distribucion anunciada (la mas reciente por fecha de pago)
    dist = None
    for a in avisos:
        d = a.get("distribucion")
        if d and (d.get("fecha_pago") or d.get("monto")):
            clave_orden = (d.get("fecha_pago") or a["fecha"][:10])
            if not dist or clave_orden > dist["_o"]:
                dist = dict(d, aviso_id=a["id"], anunciada=a["fecha"][:10], url=a.get("url", ""), _o=clave_orden)
    if dist:
        dist.pop("_o", None)

    mer = mercado(clave, e.get("serie", ""))
    nuevo = {
        "clave": clave, "nombre": e["nombre"], "tipo": e["tipo"], "bolsa": e.get("bolsa", ""),
        "serie": e.get("serie", ""), "sitio": e.get("sitio", ""), "cbfis": e.get("cbfis"),
        "precio": mer["precio"] if mer else fib.get("precio"),
        "precios": mer["precios"] if mer else fib.get("precios", []),
        "pagos": mer["pagos"] if mer else fib.get("pagos", []),
        "ficha": ficha, "avisos": avisos, "distribucion": dist,
        "historial": fib.get("historial", []), "hist_intentos": fib.get("hist_intentos", {}),
        "v_avisos": fib.get("v_avisos"),
    }
    if ficha.get("con_ia") and ficha.get("v") == VERSION_FICHA:
        poner_en_historial(nuevo, ficha)
    derivados(nuevo, e)
    guardar(ruta, nuevo)
    return nuevo, nuevos_avisos, trim


def fila_indice(fib):
    ficha = fib.get("ficha") or {}
    num = ficha.get("num") or {}
    rend = fib.get("rendimiento") or {}
    utiles = [a for a in fib["avisos"] if not a.get("ingles") and not a.get("rutina")]
    ult = utiles[0] if utiles else None
    return {
        "clave": fib["clave"], "nombre": fib["nombre"], "tipo": fib["tipo"], "bolsa": fib["bolsa"],
        "precio": (fib.get("precio") or {}).get("valor"),
        "var_1a": fib.get("var_1a"),
        "rendimiento": rend.get("pct"), "rend_base": rend.get("base"),
        "suma_12m": rend.get("suma_12m"), "pagos_12m": rend.get("pagos_12m"),
        "cap": fib.get("capitalizacion"),
        "periodo": ficha.get("periodo", ""),
        "ocupacion": (ficha.get("datos") or {}).get("ocupacion"),
        "ltv": (ficha.get("datos") or {}).get("ltv"),
        "ocupacion_num": num.get("ocupacion_pct"), "ltv_num": num.get("ltv_pct"),
        "nav_num": num.get("nav_por_cbfi") if num.get("moneda", "MXN") == "MXN" else None,
        "desc_nav": fib.get("desc_nav"),
        "tend": {k: v for k, v in (fib.get("tendencia") or {}).items() if k in ("ocupacion_pct", "ltv_pct")},
        "en_corto": ficha.get("en_corto", ""),
        "distribucion": ({k: fib["distribucion"].get(k) for k in ("monto", "monto_num", "fecha_pago", "fecha_ex",
                                                                    "periodo")}
                         if fib.get("distribucion") else None),
        "ultimo": {"fecha": ult["fecha"], "titulo": ult.get("titular") or ult["titulo"],
                   "categoria": ult["categoria"]} if ult else None,
    }


def armar_calendario(fibs):
    """Pagos anunciados (por los avisos) y pagos recientes ya hechos (por el historial de mercado)."""
    hoy = dt.datetime.now(CDMX).date()
    desde = (hoy - dt.timedelta(days=120)).isoformat()
    pagos = []
    for fib in fibs:
        anunciados = {}
        for a in fib["avisos"]:
            d = a.get("distribucion")
            if d and d.get("fecha_pago") and d["fecha_pago"] >= desde:
                anunciados[d["fecha_pago"]] = {
                    "clave": fib["clave"], "nombre": fib["nombre"], "tipo": "anunciado",
                    "monto": d.get("monto") or "", "monto_num": d.get("monto_num"),
                    "fecha_pago": d["fecha_pago"], "fecha_ex": d.get("fecha_ex"),
                    "periodo": d.get("periodo") or "", "url": a.get("url", ""), "aviso_id": a["id"]}
        pagos.extend(anunciados.values())
        fechas = [dt.date.fromisoformat(f) for f in anunciados]
        for p in fib.get("pagos") or []:
            if p["fecha"] < desde:
                continue
            ex = dt.date.fromisoformat(p["fecha"])
            if any(abs((ex - f).days) <= 12 for f in fechas):
                continue          # ya esta como pago anunciado
            pagos.append({"clave": fib["clave"], "nombre": fib["nombre"], "tipo": "historial",
                          "monto": "$%.4f" % p["monto"], "monto_num": p["monto"],
                          "fecha_pago": None, "fecha_ex": p["fecha"], "periodo": "", "url": ""})
    pagos.sort(key=lambda p: p.get("fecha_pago") or p.get("fecha_ex") or "")
    return pagos


def main():
    os.makedirs(DIR_FIBRAS, exist_ok=True)
    estado = leer(os.path.join(DATA, "estado.json"), {})
    vistos = set(estado.get("vistos", []))
    emisoras = cargar_emisoras()
    if SOLO:
        emisoras = [e for e in emisoras if e["clave"] in SOLO]
    if not emisoras:
        log("No se pudo obtener la lista de fibras.", errores)
        sys.exit(1)
    log(f"Fibras: {len(emisoras)} | IA: {'si' if LLAVE else 'NO (sin llave)'} | modelo {MODELO}")

    fibs, novedades, fallas, trimestrales = {}, [], 0, {}
    for e in emisoras:
        try:
            fib, nuevos, trim = procesar(e, vistos)
            trimestrales[e["clave"]] = trim
        except Exception as ex:  # noqa
            fallas += 1
            errores.append(f"{e['clave']}: {type(ex).__name__} {ex}"[:200])
            fib = leer(os.path.join(DIR_FIBRAS, e["clave"] + ".json"), None)
            nuevos = []
            if not fib:
                continue
            fib.setdefault("avisos", [])
        fibs[e["clave"]] = fib
        for a in nuevos:
            novedades.append(dict(a, clave=fib["clave"], nombre=fib["nombre"]))
        guardar(os.path.join(DATA, "estado.json"), {"vistos": sorted(vistos)[-8000:]})
        log(f"  {e['clave']:8s} avisos nuevos: {len(nuevos):2d}  IA usada: {usos_ia}")
        time.sleep(0.4)

    # segunda vuelta: historial de trimestres anteriores (lo que alcance; el resto en la siguiente corrida)
    faltan_hist = 0
    for e in emisoras:
        fib = fibs.get(e["clave"])
        if not fib or e["clave"] not in trimestrales:
            continue
        try:
            n = completar_historial(fib, e, trimestrales[e["clave"]])
        except Exception as ex:  # noqa
            errores.append(f"historial {e['clave']}: {type(ex).__name__} {ex}"[:200])
            n = 0
        if n:
            derivados(fib, e)
            guardar(os.path.join(DIR_FIBRAS, e["clave"] + ".json"), fib)
            log(f"  {e['clave']:8s} trimestres anteriores leidos: {n}  IA usada: {usos_ia}")
        if (fib.get("ficha") or {}).get("anio") and len(fib.get("historial") or []) < 2:
            faltan_hist += 1

    lista = [fibs[c] for c in sorted(fibs)]
    frescos = {}
    for fib in lista:
        for a in fib["avisos"]:
            frescos[(fib["clave"], a["id"])] = dict(a, clave=fib["clave"], nombre=fib["nombre"])

    # novedades: las nuevas + las anteriores, sin duplicados en ingles, maximo 100
    ruta_nov = os.path.join(DATA, "novedades.json")
    previas = leer(ruta_nov, {}).get("avisos", [])
    todas = {(a["clave"], a["id"]): a for a in previas}
    for a in novedades:
        todas[(a["clave"], a["id"])] = a
    for k in list(todas):
        if k in frescos:
            todas[k] = frescos[k]      # por si el aviso se completo o corrigio despues
        todas[k].setdefault("rutina", es_rutina(todas[k]["titulo"]) or todas[k]["categoria"] == "recompra")
    lista_nov = sorted([a for a in todas.values() if not a.get("ingles")], key=lambda a: -a["ms"])[:100]

    # buscador: todos los avisos guardados, en version ligera
    titulares = sorted([{"c": c, "i": a["id"], "f": a["fecha"][:10], "k": a["categoria"],
                         "m": 1 if a.get("importante") else 0, "r": 1 if a.get("rutina") else 0,
                         "t": a.get("titular") or a["titulo"]}
                        for (c, _), a in frescos.items() if not a.get("ingles")], key=lambda x: x["f"], reverse=True)

    ahora = dt.datetime.now(CDMX).strftime("%Y-%m-%dT%H:%M")
    hubo_cambios = bool([a for a in novedades if not a.get("ingles")])
    prev_idx = leer(os.path.join(DATA, "indice.json"), {})
    guardar(ruta_nov, {"avisos": lista_nov})
    guardar(os.path.join(DATA, "titulares.json"), {"avisos": titulares})
    guardar(os.path.join(DATA, "calendario.json"), {"pagos": armar_calendario(lista)})
    guardar(os.path.join(DATA, "indice.json"), {
        "version": 3, "revisado": ahora,
        "actualizado": ahora if hubo_cambios or not prev_idx.get("actualizado") else prev_idx["actualizado"],
        "ultimo_id": max([a["id"] for a in lista_nov], default=0),
        "con_ia": bool(LLAVE), "categorias": NOMBRE_CATEGORIA,
        "fibras": sorted([fila_indice(f) for f in lista], key=lambda x: x["nombre"]),
        "errores": errores[-12:],
        "pendientes": {"historial": faltan_hist},
        "consumo": {"consultas": usos_ia, "tokens_entrada": consumo["entrada"], "tokens_salida": consumo["salida"]},
    })
    guardar(os.path.join(DATA, "estado.json"), {"vistos": sorted(vistos)[-8000:]})
    log(f"Listo. Avisos nuevos: {len(novedades)} | consultas a la IA: {usos_ia} | tokens: {consumo} | "
        f"fallas: {fallas} | minutos: {round((time.time() - INICIO) / 60, 1)}")
    for er in errores[-12:]:
        log("  aviso:", er)
    if fallas == len(emisoras):
        sys.exit(1)


if __name__ == "__main__":
    main()
