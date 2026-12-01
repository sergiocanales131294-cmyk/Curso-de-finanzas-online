"""Genera las clases del curso (formato de app/content/mNN/lNN.json) usando la API de Anthropic.
Uso (desde la carpeta aula):
    set ANTHROPIC_API_KEY=tu_clave
    python tools/generar_contenido.py                # todo lo que falte
    python tools/generar_contenido.py --modulo 2     # solo un módulo
    python tools/generar_contenido.py --force        # regenerar existentes
Es reanudable: salta las clases que ya existen. Revisa el resultado antes de publicar."""
import argparse, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent / "app" / "content"
KEY = os.getenv("ANTHROPIC_API_KEY", "")
PROVIDER = os.getenv("PROVIDER", "anthropic")          # "anthropic" o "gemini" (gratis con límites)
GKEY = os.getenv("GEMINI_API_KEY", "")
GMODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")  # revisa el nombre vigente en aistudio.google.com
MODEL = os.getenv("MODEL", "claude-sonnet-5-5")
SENSITIVE = {6, 7, 8, 9, 10}

PROMPT = """Eres un profesor de finanzas, claro y riguroso. Escribe UNA clase de 15 minutos para un curso en línea
donde un instructor virtual la explica en voz alta frente a una pizarra. No menciones inteligencia artificial: habla como instructor del curso.

Curso: Finanzas profundas. Módulo {mn}: {mt}. Clase {ln} de 10: «{lt}».
Todas las clases del módulo (para no repetir contenido ni adelantar temas): {todas}.

Devuelve ÚNICAMENTE un objeto JSON válido (sin texto antes ni después, sin ```), con esta forma:
{{"title":"{lt}","objective":"una frase","video_url":"",
 "steps":[{{"title":"título corto del paso (máx. 6 palabras)","say":"texto hablado","board":"html de pizarra"}}, ...],
 "questions":[{{"id":"1","q":"pregunta","options":["a","b","c"],"answer":"texto exacto de una opción","explanation":"por qué"}}, ...]}}

Reglas del contenido:
- Exactamente 12 pasos. Cada "say" tiene entre 150 y 190 palabras; total entre 1900 y 2300 palabras (15 minutos hablados).
- Estructura: 1 introducción con lo que se aprenderá; 2 a 9 desarrollo con ejemplos numéricos concretos y analogías; 10 errores comunes; 11 {paso11}; 12 resumen y ejercicio práctico para la semana, y adelanto de la siguiente clase.
- Texto para ser hablado: sin símbolos, sin viñetas, sin abreviaturas raras, números y porcentajes escritos de forma natural, tono cercano y profesional, español neutro. No uses comillas dobles dentro de "say".
- Válido para cualquier país: usa ejemplos en dólares, evita afirmar reglas fiscales o legales como universales; indica que varían por país.
- "board": HTML simple para la pizarra, solo con estas clases: <div class='big'>título corto</div>, <div class='coins'><span>concepto</span>...</div> (máx. 4 spans) y <div class='bars'><div style='width:50%;background:#f2c14e'>etiqueta</div>...</div> (los anchos suman 100%). Sin scripts, sin imágenes, sin atributos de eventos.
- Exactamente 14 preguntas, ids "1" a "14", 3 opciones cada una, "answer" idéntico a una de las opciones, con explicación breve. Deben evaluar comprensión, no memoria de frases.
- Es contenido educativo: no prometas resultados, no des asesoría personalizada, no sugieras ocultar dinero ni evadir impuestos o controles legales.
{extra}"""

EXTRA = "Este tema es legal/fiscal: presenta todo como planificación lícita y transparente, menciona obligaciones de reporte, y recomienda consultar a un profesional con licencia en el país del alumno."
EXTRA_P2P = ("Este módulo trata el comercio P2P: comprar y vender divisas o activos digitales entre personas en plataformas como Binance P2P, AirTM u otras, "
 "como forma de rotar capital y obtener un margen. No prometas ganancias. Explica de dónde sale el margen (diferencial entre compra y venta, volumen, rotación), con ejemplos numéricos "
 "ilustrativos aclarando que no son resultados garantizados. Incluye riesgos reales: estafas, comprobantes falsos, contracargos o reversos, bloqueo de cuentas, volatilidad, comisiones, "
 "límites y disponibilidad por país, y obligaciones fiscales y de cumplimiento (KYC/AML). No enseñes a evadir verificaciones de identidad ni a mover dinero de origen ilícito. "
 "Menciona plataformas solo como ejemplos, sin recomendarlas como inversión, aclarando que sus reglas cambian y deben verificarse.")
P11 = {True: "qué verificar en tu país (qué preguntas hacer a un profesional local y qué normas revisar)",
       False: "un ejemplo práctico completo resuelto paso a paso con números"}

def check(d):
    w = sum(len(s["say"].split()) for s in d["steps"])
    if not 1700 <= w <= 2600: raise ValueError(f"palabras fuera de rango: {w}")
    if not 10 <= len(d["steps"]) <= 14: raise ValueError("pasos")
    if len(d["questions"]) < 10: raise ValueError("preguntas")
    seen = set()
    for q in d["questions"]:
        if q["answer"] not in q["options"] or len(q["options"]) != 3 or q["id"] in seen: raise ValueError("pregunta inválida")
        seen.add(q["id"])
    blob = json.dumps(d["steps"]).lower()
    if "<script" in blob or re.search(r"on\w+\s*=", blob) or "javascript:" in blob or "<img" in blob or "<iframe" in blob:
        raise ValueError("html no permitido")

def call_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GMODEL}:generateContent"
    for _ in range(8):
        r = httpx.post(url, params={"key": GKEY}, timeout=900, json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": 16000, "temperature": 0.7, "responseMimeType": "application/json"}})
        if r.status_code in (429, 503):  # límite del plan gratis: espera y reintenta
            print("  límite de uso alcanzado, esperando 65 s...", flush=True); time.sleep(65); continue
        r.raise_for_status(); break
    else:
        raise ValueError("límite diario o de minuto agotado; vuelve a correr el archivo más tarde")
    c = r.json()["candidates"][0]
    if c.get("finishReason") == "MAX_TOKENS": raise ValueError("respuesta cortada")
    t = "".join(p.get("text", "") for p in c["content"]["parts"])
    return json.loads(t[t.index("{"): t.rindex("}") + 1])

def call(prompt):
    if PROVIDER == "gemini": return call_gemini(prompt)
    r = httpx.post("https://api.anthropic.com/v1/messages", timeout=900,
        headers={"x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": MODEL, "max_tokens": 12000, "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    j = r.json()
    if j.get("stop_reason") == "max_tokens": raise ValueError("respuesta cortada")
    t = "".join(b.get("text", "") for b in j["content"])
    return json.loads(t[t.index("{"): t.rindex("}") + 1])

def make(m, i, force):
    out = ROOT / f"m{m['n']:02d}" / f"l{i:02d}.json"
    if out.exists() and not force: return f"= {m['n']}.{i} ya existe"
    todas = "; ".join(f"{k+1}. {t}" for k, t in enumerate(m["lessons"]))
    sens = m["n"] in SENSITIVE
    prompt = PROMPT.format(mn=m["n"], mt=m["title"], ln=i, lt=m["lessons"][i-1], todas=todas,
                           paso11=P11[sens], extra=EXTRA if sens else (EXTRA_P2P if m["n"] == 2 and i >= 6 else ""))
    for intento in range(1, 4):
        try:
            d = call(prompt); check(d)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
            return f"OK {m['n']}.{i} {m['lessons'][i-1]}"
        except Exception as e:
            print(f"  reintento {m['n']}.{i} ({intento}/3): {e}", flush=True); time.sleep(5)
    return f"FALLÓ {m['n']}.{i}"

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--modulo", type=int); ap.add_argument("--force", action="store_true")
    ap.add_argument("--clases", help="lista separada por comas, ej. 6,7,8"); ap.add_argument("--workers", type=int, default=1 if PROVIDER == "gemini" else 3); a = ap.parse_args()
    if PROVIDER == "gemini" and not GKEY: sys.exit("Falta GEMINI_API_KEY")
    if PROVIDER != "gemini" and not KEY: sys.exit("Falta ANTHROPIC_API_KEY")
    mods = json.loads((ROOT / "curso.json").read_text("utf-8"))["modules"]
    jobs = [(m, i) for m in mods if not a.modulo or m["n"] == a.modulo for i in range(1, len(m["lessons"]) + 1) if not a.clases or str(i) in a.clases.split(",")]
    print(f"{len(jobs)} clases a procesar con {GMODEL if PROVIDER == 'gemini' else MODEL}", flush=True)
    with ThreadPoolExecutor(a.workers) as ex:
        for res in ex.map(lambda j: make(*j, a.force), jobs): print(res, flush=True)
