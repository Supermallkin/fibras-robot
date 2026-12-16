#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Robot de fibras mexicanas.

Revisa los avisos y reportes que las fibras publican en BMV y BIVA (a traves del
banco de informacion de BIVA, que reune a las dos bolsas), los clasifica, los
resume con DeepSeek y deja archivos JSON en la carpeta data/ para que la app los lea.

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
MAX_IA = int(os.environ.get("MAX_IA", "150"))          # tope de consultas a la IA por corrida
AVISOS_INICIALES = int(os.environ.get("AVISOS_INICIALES", "8"))
DIAS_INICIALES = int(os.environ.get("DIAS_INICIALES", "200"))
MAX_AVISOS_GUARDADOS = 60
SOLO = [c for c in os.environ.get("SOLO", "").upper().split(",") if c]  # para pruebas

CDMX = dt.timezone(dt.timedelta(hours=-6))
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
          "dejar sin efectos", "carta indeval", "opinion legal", "titulo depositado"]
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
def ia(sistema, usuario, max_tokens=1200):
    """Devuelve un dict (JSON de la IA) o None."""
    global usos_ia
    if not LLAVE or usos_ia >= MAX_IA:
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
                motivo = "respuesta vacia (%s)" % ch.get("finish_reason")
                return _falla(motivo)          # reintentar lo mismo solo gastaria saldo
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
    "Formato: {\"resumen\": \"1 a 3 frases claras con lo esencial\", "
    "\"puntos\": [\"hasta 4 datos concretos: montos, fechas, monto por CBFI, fecha ex-derecho y de pago, "
    "precio de la oferta, propiedades, etc.\"], "
    "\"importancia\": \"alta|media|baja\", "
    "\"categoria\": \"trimestral|distribucion|oferta|adquisicion|deuda|asamblea|calificacion|directivos|otro\"} "
    "Importancia alta: pago de distribuciones, ofertas o emisiones de CBFIs (follow-on, suscripcion), "
    "compras o ventas relevantes de propiedades, resultados trimestrales, ofertas de adquisicion. "
    "Baja: tramites rutinarios."
)

SIS_FICHA = (
    "Eres un analista de fibras mexicanas. Te doy el reporte trimestral oficial de una fibra. "
    "Extrae sus datos y responde SOLO con JSON valido, en espanol de Mexico. "
    "Usa unicamente cifras que aparezcan en el texto; si un dato no aparece pon null. No calcules ni estimes. "
    "Cada valor va como texto corto con su unidad tal como lo reporta la fibra (ej. \"95.2%\", "
    "\"11.1 millones de m2\", \"Ps. 7,420 millones\"). "
    "Formato: {\"periodo\": \"3T26\", \"resumen\": \"3 a 5 frases: como le fue en el trimestre y que cambio\", "
    "\"puntos_clave\": [\"hasta 6 hechos importantes del trimestre\"], "
    "\"datos\": {\"ocupacion\": null, \"area_rentable\": null, \"propiedades\": null, "
    "\"ingresos\": null, \"noi\": null, \"margen_noi\": null, \"ffo\": null, \"affo\": null, "
    "\"distribucion_por_cbfi\": null, \"ltv\": null, \"deuda_total\": null, \"valor_propiedades\": null, "
    "\"nav_por_cbfi\": null, \"renta_promedio\": null, \"plazo_contratos\": null}, "
    "\"distribucion_num\": null, \"distribucion_frecuencia\": null, "
    "\"otros\": [{\"nombre\": \"\", \"valor\": \"\"}]} "
    "distribucion_num = el monto en pesos por CBFI de la distribucion del periodo, como numero (o null). "
    "distribucion_frecuencia = \"mensual\", \"trimestral\", \"semestral\" o \"anual\" (o null). "
    "En \"otros\" pon hasta 8 datos utiles que no quepan arriba (para fibras E o hipotecarias: "
    "aforo, trafico, cartera, morosidad, energia transmitida, etc.)."
)


# ---------------------------------------------------------------- avisos y fichas
def hacer_aviso(doc, tipo_fibra, nombre):
    cat = clasificar(doc["titulo"])
    ingles = es_ingles(doc["titulo"])
    a = {
        "id": doc["id"], "fecha": iso(doc["ms"]), "ms": doc["ms"], "titulo": doc["titulo"],
        "categoria": cat, "importante": cat in IMPORTANTES and not ingles,
        "resumen": "", "puntos": [], "ingles": ingles,
        "url": doc["archivos"].get("pdf") or doc["archivos"].get("html") or doc["archivos"].get("xbrl") or "",
        "con_ia": False,
    }
    if ingles or es_rutina(doc["titulo"]) or not LLAVE or usos_ia >= MAX_IA:
        if es_rutina(doc["titulo"]):
            a["importante"] = False
        return a
    txt = texto_de(doc)
    if len(txt) < 200:
        return a
    r = ia(SIS_AVISO, f"Fibra: {nombre} ({doc['clave']}, {tipo_fibra})\nTitulo del aviso: {doc['titulo']}\n"
                      f"Fecha: {a['fecha']}\n\nDOCUMENTO:\n{txt[:26000]}", 1000)
    if r:
        a["resumen"] = str(r.get("resumen") or "").strip()[:700]
        a["puntos"] = [str(p).strip()[:240] for p in (r.get("puntos") or []) if str(p).strip()][:4]
        if cat == "otro" and r.get("categoria") in NOMBRE_CATEGORIA:
            a["categoria"] = r["categoria"]
        imp = str(r.get("importancia") or "").lower()
        a["importante"] = (a["categoria"] in IMPORTANTES and imp != "baja") or imp == "alta"
        a["con_ia"] = True
    return a


def hacer_ficha(doc, tipo_fibra, nombre):
    per = periodo_trimestral(doc["titulo"])
    f = {
        "doc_id": doc["id"], "fecha": iso(doc["ms"]),
        "periodo": (f"{per[1]}T{str(per[0])[2:]}" + (" (dictaminado)" if per[2] else "")) if per else "",
        "resumen": "", "puntos_clave": [], "datos": {}, "otros": [],
        "url": doc["archivos"].get("pdf") or doc["archivos"].get("html") or doc["archivos"].get("xbrl") or "",
        "con_ia": False,
    }
    if not LLAVE or usos_ia >= MAX_IA:
        return f
    txt = recorte_trimestral(texto_de(doc, trimestral=True))
    if len(txt) < 800:
        return f
    r = ia(SIS_FICHA, f"Fibra: {nombre} ({doc['clave']}, tipo: {tipo_fibra})\n"
                      f"Documento: {doc['titulo']}\n\nREPORTE:\n{txt}", 3000)
    if r:
        f["resumen"] = str(r.get("resumen") or "").strip()[:1200]
        f["puntos_clave"] = [str(p).strip()[:260] for p in (r.get("puntos_clave") or []) if str(p).strip()][:6]
        datos = r.get("datos") or {}
        f["datos"] = {k: str(v).strip()[:80] for k, v in datos.items()
                      if v not in (None, "", "null") and isinstance(k, str)}
        f["otros"] = [{"nombre": str(o.get("nombre", "")).strip()[:60], "valor": str(o.get("valor", "")).strip()[:80]}
                      for o in (r.get("otros") or []) if isinstance(o, dict) and o.get("nombre") and o.get("valor")][:8]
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


def precio(clave, serie):
    if not serie:
        return None
    sim = f"{clave}{serie.replace('-', '')}.MX"
    try:
        d = bajar_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{sim}?range=5d&interval=1d",
                       intentos=1, timeout=15)
        m = d["chart"]["result"][0]["meta"]
        p = m.get("regularMarketPrice")
        if not p:
            return None
        return {"valor": round(float(p), 2), "moneda": m.get("currency") or "MXN",
                "fecha": iso((m.get("regularMarketTime") or 0) * 1000), "simbolo": sim}
    except Exception:
        return None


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
                  and clasificar(d["titulo"]) != "anual"]
        elegidos = sorted(utiles, key=lambda d: -d["ms"])[:AVISOS_INICIALES]
        for d in pendientes:
            if d not in elegidos:
                vistos.add(d["id"])
        pendientes = elegidos
    for d in sorted(pendientes, key=lambda d: d["ms"]):
        a = hacer_aviso(d, e["tipo"], e["nombre"])
        if LLAVE and not a["con_ia"] and not a["ingles"] and not es_rutina(d["titulo"]) and usos_ia >= MAX_IA:
            continue   # se acabo el tope de IA: se queda pendiente para la siguiente corrida
        avisos.append(a)
        vistos.add(d["id"])
        nuevos_avisos.append(a)

    # reporte trimestral mas reciente
    ficha = fib.get("ficha") or {}
    try:
        trim = [d for d in docs_de(clave, "&tipoInformacion=17", 12) if periodo_trimestral(d["titulo"])]
    except Exception as ex:  # noqa
        errores.append(f"trimestrales {clave}: {ex}")
        trim = []
    if trim:
        mejor = max(trim, key=lambda d: (periodo_trimestral(d["titulo"])[:2], d["ms"]))
        cambio = mejor["id"] != ficha.get("doc_id")
        intentos = 0 if cambio else int(ficha.get("intentos", 0))
        falta_ia = LLAVE and not ficha.get("con_ia") and intentos < 3
        if cambio or falta_ia:
            nueva = hacer_ficha(mejor, e["tipo"], e["nombre"])
            if not nueva["con_ia"]:
                nueva["intentos"] = intentos + (1 if LLAVE else 0)
                if not cambio:
                    ficha["intentos"] = nueva["intentos"]
            if nueva["con_ia"] or not ficha or mejor["id"] != ficha.get("doc_id"):
                if mejor["id"] != ficha.get("doc_id") and not primera:
                    nuevos_avisos.append({
                        "id": mejor["id"], "fecha": nueva["fecha"], "ms": mejor["ms"],
                        "titulo": "Reporte trimestral " + nueva["periodo"], "categoria": "trimestral",
                        "importante": True, "resumen": nueva["resumen"], "puntos": nueva["puntos_clave"][:4],
                        "ingles": False, "url": nueva["url"], "con_ia": nueva["con_ia"]})
                    avisos.append(nuevos_avisos[-1])
                ficha = nueva

    avisos = sorted({a["id"]: a for a in avisos}.values(), key=lambda a: -a["ms"])[:MAX_AVISOS_GUARDADOS]

    pr = precio(clave, e.get("serie", "")) or fib.get("precio")
    rend = None
    if pr and ficha.get("distribucion_num") and ficha.get("distribucion_frecuencia"):
        veces = {"mensual": 12, "trimestral": 4, "semestral": 2, "anual": 1}[ficha["distribucion_frecuencia"]]
        anual = ficha["distribucion_num"] * veces
        if 0 < anual < pr["valor"]:
            rend = {"pct": round(anual / pr["valor"] * 100, 2), "anualizado": round(anual, 4),
                    "nota": "Estimado: última distribución anualizada entre el precio actual"}
    cap = None
    if pr and e.get("cbfis"):
        cap = round(pr["valor"] * e["cbfis"])

    fib = {
        "clave": clave, "nombre": e["nombre"], "tipo": e["tipo"], "bolsa": e.get("bolsa", ""),
        "serie": e.get("serie", ""), "sitio": e.get("sitio", ""), "cbfis": e.get("cbfis"),
        "precio": pr, "rendimiento": rend, "capitalizacion": cap,
        "ficha": ficha, "avisos": avisos,
    }
    guardar(ruta, fib)
    return fib, nuevos_avisos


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

    indice, novedades, fallas = [], [], 0
    for e in emisoras:
        try:
            fib, nuevos = procesar(e, vistos)
        except Exception as ex:  # noqa
            fallas += 1
            errores.append(f"{e['clave']}: {ex}")
            fib = leer(os.path.join(DIR_FIBRAS, e["clave"] + ".json"), None)
            nuevos = []
            if not fib:
                continue
        ult = fib["avisos"][0] if fib["avisos"] else None
        indice.append({
            "clave": fib["clave"], "nombre": fib["nombre"], "tipo": fib["tipo"], "bolsa": fib["bolsa"],
            "precio": (fib.get("precio") or {}).get("valor"),
            "rendimiento": (fib.get("rendimiento") or {}).get("pct"),
            "periodo": (fib.get("ficha") or {}).get("periodo", ""),
            "ocupacion": ((fib.get("ficha") or {}).get("datos") or {}).get("ocupacion"),
            "ultimo": {"fecha": ult["fecha"], "titulo": ult["titulo"], "categoria": ult["categoria"]} if ult else None,
        })
        for a in nuevos:
            novedades.append(dict(a, clave=fib["clave"], nombre=fib["nombre"]))
        guardar(os.path.join(DATA, "estado.json"), {"vistos": sorted(vistos)[-8000:]})
        log(f"  {e['clave']:8s} avisos nuevos: {len(nuevos):2d}  IA usada: {usos_ia}")
        time.sleep(0.4)

    # novedades: las nuevas + las anteriores, maximo 120
    ruta_nov = os.path.join(DATA, "novedades.json")
    previas = leer(ruta_nov, {}).get("avisos", [])
    todas = {(a["clave"], a["id"]): a for a in previas}
    for a in novedades:
        todas[(a["clave"], a["id"])] = a
    lista_nov = sorted(todas.values(), key=lambda a: -a["ms"])[:120]

    ahora = dt.datetime.now(CDMX).strftime("%Y-%m-%dT%H:%M")
    hubo_cambios = bool(novedades)
    prev_idx = leer(os.path.join(DATA, "indice.json"), {})
    guardar(ruta_nov, {"avisos": lista_nov})
    guardar(os.path.join(DATA, "indice.json"), {
        "version": 1, "revisado": ahora,
        "actualizado": ahora if hubo_cambios or not prev_idx.get("actualizado") else prev_idx["actualizado"],
        "ultimo_id": max([a["id"] for a in lista_nov], default=0),
        "con_ia": bool(LLAVE), "categorias": NOMBRE_CATEGORIA,
        "fibras": sorted(indice, key=lambda x: x["nombre"]),
        "errores": errores[-12:],
        "consumo": {"consultas": usos_ia, "tokens_entrada": consumo["entrada"], "tokens_salida": consumo["salida"]},
    })
    guardar(os.path.join(DATA, "estado.json"), {"vistos": sorted(vistos)[-8000:]})
    log(f"Listo. Avisos nuevos: {len(novedades)} | consultas a la IA: {usos_ia} | tokens: {consumo} | fallas: {fallas}")
    for er in errores[-12:]:
        log("  aviso:", er)
    if fallas == len(emisoras):
        sys.exit(1)


if __name__ == "__main__":
    main()
