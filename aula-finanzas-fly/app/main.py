"""Aula de Finanzas: registro, pago por suscripcion, curso por niveles con examen,
certificado verificable, programa de referidos con ventana de 30 dias, estado alumni
(renovacion $10/mes) y panel de administracion."""
import hashlib, hmac, io, json, os, random, secrets, sqlite3, sys
# Import robusto: funciona tanto si se lanza como `uvicorn app.main:app`
# (desde la raíz del proyecto) como `uvicorn main:app` (desde app/).
try:
    from app.db import get_db, init_db
except ImportError:
    from db import get_db, init_db
# from contextlib import closing  # ya no se usa, reemplazado por get_db()
from datetime import datetime, timezone, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # Pillow es obligatoria ahora, pero evitamos romper el arranque
    Image = ImageDraw = ImageFont = None

BASE = Path(__file__).parent
DB = os.getenv("DB_PATH", "aula.db")
APP_URL = os.getenv("APP_URL", "http://localhost:8000")
LS_KEY = os.getenv("LEMONSQUEEZY_API_KEY", "")
LS_STORE = os.getenv("LEMONSQUEEZY_STORE_ID", "")
LS_VARIANT = os.getenv("LEMONSQUEEZY_VARIANT_ID", "")          # suscripcion principal $29
LS_ALUMNI_VARIANT = os.getenv("LEMONSQUEEZY_ALUMNI_VARIANT_ID", "")  # suscripcion alumni $10
LS_HOOK = os.getenv("LEMONSQUEEZY_WEBHOOK_SECRET", "")
PRICE = os.getenv("PRICE_LABEL", "29 USD / mes")
ALUMNI_PRICE = os.getenv("ALUMNI_PRICE_LABEL", "10 USD / mes")
DEV = os.getenv("DEV_MODE") == "1"
REF_FIXED = float(os.getenv("REFERRAL_FIXED", "20"))        # comision fija en USD por pago (0 = usar porcentaje)
REF_PCT = float(os.getenv("REFERRAL_PCT", "69"))            # solo si REFERRAL_FIXED=0
REF_MONTHS = int(os.getenv("REFERRAL_MONTHS", "1"))         # cuantos pagos de cada referido generan comision
REF_MIN = os.getenv("REFERRAL_MIN_PAYOUT", "60")            # saldo minimo para retirar (USD)
REF_WINDOW_DAYS = int(os.getenv("REFERRAL_WINDOW_DAYS", "30"))  # dias gratis para referir tras completar el curso
CONTACT = os.getenv("CONTACT_EMAIL", "")
ADMINS = {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}
PASS_RATIO, EXAM_SIZE, LESSONS_PER_MODULE = 0.8, 6, 10
FONTS = BASE / "static" / "fonts"
ADS = BASE / "static" / "ads"

# Lifespan: inicializa DB y ejecuta migraciones al arranque.
# Garantiza que las tablas existan en el primer deploy del volumen vacío.
from contextlib import asynccontextmanager

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _migrate_columns()    # agrega columnas nuevas a users si faltan (DBs viejas)
    init_db()              # crea tablas y indices que falten (idempotente)
    yield

app = FastAPI(title="Aula de Finanzas", lifespan=_lifespan)
app.add_middleware(SessionMiddleware, secret_key=os.environ["SECRET_KEY"], same_site="lax",
                   https_only=os.getenv("HTTPS_ONLY") == "1", max_age=60 * 60 * 24 * 14)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
tpl = Jinja2Templates(directory=BASE / "templates")
CURSO = json.loads((BASE / "content" / "curso.json").read_text("utf-8"))["modules"]


# ---------- base de datos ----------
def db():
    """Compat: devuelve una conexión suelta (sin auto-commit/cerrar).
    Preferido: usar `with get_db() as c:` desde el código nuevo."""
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

# Migraciones de columnas (idempotentes). Se ejecutan en lifespan al arranque.
_MIGRATION_COLS = ("ref_code TEXT", "referred_by TEXT", "course_completed_at TEXT",
                   "alumni_until TEXT", "ref_window_until TEXT")

def _migrate_columns():
    """Agrega columnas nuevas a la tabla users si no existen (idempotente).
    Solo corre el ALTER TABLE; el índice lo crea init_db() al final."""
    try:
        with get_db() as c:
            for col in _MIGRATION_COLS:
                try:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass
    except sqlite3.OperationalError:
        # La tabla users todavía no existe (DB recién creada): init_db la creará
        # con todas las columnas incluidas.
        pass


def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")

def parse_dt(s):
    if not s: return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def remember_ref(request):
    code = (request.query_params.get("ref") or "").strip().upper()[:20]
    if code.replace("_", "").isalnum(): request.session["ref"] = code

def asset_v():
    return int(max(f.stat().st_mtime for f in (BASE / "static").iterdir() if f.is_file()))

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()

def check_pw(pw, stored):
    salt, _ = stored.split("$")
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(salt)), stored)

def current_user(request):
    uid = request.session.get("uid")
    if not uid: return None
    with get_db() as c:
        return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def is_admin(u): return bool(u) and u["email"] in ADMINS

def can_open(u, done, m, l): return is_admin(u) or lesson_open(done, m, l)

def done_keys(uid):
    with get_db() as c:
        return {r["key"] for r in c.execute("SELECT key FROM progress WHERE user_id=?", (uid,))}

def lesson_data(m, l):
    p = BASE / "content" / f"m{m:02d}" / f"l{l:02d}.json"
    return json.loads(p.read_text("utf-8")) if p.exists() else None

def module_done(done, m): return all(f"{m}-{i}" in done for i in range(1, LESSONS_PER_MODULE + 1))
def module_open(done, m): return m == 1 or module_done(done, m - 1)
def lesson_open(done, m, l): return module_open(done, m) and (l == 1 or f"{m}-{l-1}" in done)

def course_complete(u):
    """Completo cuando se genero el certificado final (course_completed_at)."""
    return bool(u) and bool(u["course_completed_at"])

def window_active(u):
    t = parse_dt(u["ref_window_until"]) if u else None
    return bool(t) and t > datetime.now(timezone.utc)

def alumni_active(u):
    t = parse_dt(u["alumni_until"]) if u else None
    return bool(t) and t > datetime.now(timezone.utc)

def is_active(u):
    if is_admin(u): return True
    if alumni_active(u): return True
    if u["sub_status"] in ("active", "on_trial"): return True
    if u["sub_status"] == "cancelled" and u["ends_at"]:
        t = parse_dt(u["ends_at"])
        if t and t > datetime.now(timezone.utc): return True
    # ventana gratuita de 30 dias tras completar el curso: acceso de repaso
    if course_complete(u) and window_active(u): return True
    return False

def ref_eligible(u):
    """Acceso al menu de referidos: admin, o curso completo + (ventana gratis o alumni o suscripcion)."""
    if is_admin(u): return True
    if not u or not course_complete(u): return False
    return window_active(u) or alumni_active(u) or is_active(u)

def ref_window_state(u):
    """Devuelve ('active'|'expired'|'none', deadline_iso)."""
    t = parse_dt(u["ref_window_until"]) if u and u["ref_window_until"] else None
    if not t: return "none", None
    return ("active" if t > datetime.now(timezone.utc) else "expired"), t.isoformat()

def make_ref_code(uid): return f"AUFN_{uid:05d}"

def ensure_ref_code(u):
    """Activa el codigo de referido de un alumno que completo el curso (idempotente)."""
    if not u or u["ref_code"]: return u["ref_code"]
    code = make_ref_code(u["id"])
    with get_db() as c:
        c.execute("UPDATE users SET ref_code=? WHERE id=? AND ref_code IS NULL", (code, u["id"]))
        c.commit()
    return code

def render(request, name, **ctx):
    u = current_user(request)
    return tpl.TemplateResponse(request, name, {
        "user": u, "price": PRICE, "alumni_price": ALUMNI_PRICE, "dev": DEV, "asset_v": asset_v(),
        "ref_text": f"{REF_FIXED:g} USD" if REF_FIXED > 0 else f"{REF_PCT:g}%",
        "ref_when": ("por la primera suscripción de cada persona que se registre con tu enlace" if REF_MONTHS == 1
                     else f"por cada uno de los primeros {REF_MONTHS} pagos de cada persona que se registre con tu enlace"),
        "ref_months": REF_MONTHS, "ref_min": REF_MIN, "ref_window_days": REF_WINDOW_DAYS, "contact": CONTACT,
        "adm": is_admin(u), "refok": ref_eligible(u), **ctx})

def gate(request):
    u = current_user(request)
    if not u: return None, RedirectResponse("/login", 303)
    if not is_active(u): return u, RedirectResponse("/suscribirse", 303)
    return u, None

def admin_only(u):
    return u if is_admin(u) else None


# ---------- paginas publicas ----------
@app.get("/")
def home(request: Request):
    remember_ref(request)
    return render(request, "home.html", modules=CURSO, n=LESSONS_PER_MODULE, preview=lesson_data(1, 1) is not None)

@app.get("/muestra")
def preview(request: Request):
    data = lesson_data(1, 1)
    if not data: raise HTTPException(404)
    return render(request, "leccion.html", m=1, l=1, lesson=data, mod=CURSO[0], pos=None, preview=True)

@app.get("/terminos")
def terms(request: Request): return render(request, "terminos.html")

@app.get("/privacidad")
def privacy(request: Request): return render(request, "privacidad.html")

@app.get("/verificar/{code}")
def verify(request: Request, code: str):
    with get_db() as c:
        r = c.execute("SELECT * FROM certs WHERE code=?", (code.upper(),)).fetchone()
    return render(request, "verificar.html", cert=r)


# ---------- registro, login, pago ----------
@app.get("/registro")
def register_form(request: Request):
    remember_ref(request)
    return render(request, "registro.html", error=None)

@app.post("/registro")
def register(request: Request, name: str = Form(...), email: str = Form(...), country: str = Form(...),
             password: str = Form(...), password2: str = Form(...), terms: str = Form(None)):
    email = email.strip().lower()
    err = None
    if len(name.strip()) < 3: err = "Escribe tu nombre completo."
    elif "@" not in email or "." not in email: err = "Correo no válido."
    elif len(password) < 10: err = "La contraseña debe tener al menos 10 caracteres."
    elif password != password2: err = "Las contraseñas no coinciden."
    elif not terms: err = "Debes aceptar los términos y la política de privacidad."
    if err: return render(request, "registro.html", error=err)
    ref = (request.session.get("ref") or "").upper()
    try:
        with get_db() as c:
            if ref and not c.execute("SELECT 1 FROM users WHERE ref_code=?", (ref,)).fetchone(): ref = ""
            cur = c.execute("INSERT INTO users(email,pw,name,country,accepted_terms_at,created,referred_by) VALUES(?,?,?,?,?,?,?)",
                            (email, hash_pw(password), name.strip(), country.strip(), now(), now(), ref or None))
            c.commit()
            request.session["uid"] = cur.lastrowid
    except sqlite3.IntegrityError:
        return render(request, "registro.html", error="Ese correo ya está registrado. Inicia sesión.")
    return RedirectResponse("/suscribirse", 303)

@app.get("/login")
def login_form(request: Request): return render(request, "login.html", error=None)

@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    with get_db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
    if not u or not check_pw(password, u["pw"]):
        return render(request, "login.html", error="Correo o contraseña incorrectos.")
    request.session.clear(); request.session["uid"] = u["id"]
    return RedirectResponse("/curso", 303)

@app.get("/salir")
def logout(request: Request):
    request.session.clear(); return RedirectResponse("/", 303)

@app.get("/suscribirse")
def subscribe(request: Request):
    u = current_user(request)
    if not u: return RedirectResponse("/registro", 303)
    if is_active(u): return RedirectResponse("/curso", 303)
    return render(request, "suscribirse.html", modules=CURSO, n=LESSONS_PER_MODULE,
                  completed=course_complete(u), alumni_variant_ok=bool(LS_ALUMNI_VARIANT))

@app.post("/pagar")
def pay(request: Request):
    u = current_user(request)
    if not u: return RedirectResponse("/login", 303)
    body = {"data": {"type": "checkouts", "attributes": {
        "checkout_data": {"email": u["email"], "name": u["name"], "custom": {"user_id": str(u["id"])}},
        "product_options": {"redirect_url": f"{APP_URL}/curso"}},
        "relationships": {"store": {"data": {"type": "stores", "id": LS_STORE}},
                          "variant": {"data": {"type": "variants", "id": LS_VARIANT}}}}}
    h = {"Authorization": f"Bearer {LS_KEY}", "Accept": "application/vnd.api+json",
         "Content-Type": "application/vnd.api+json"}
    r = httpx.post("https://api.lemonsqueezy.com/v1/checkouts", json=body, headers=h, timeout=20)
    if r.status_code >= 300: raise HTTPException(502, "No se pudo iniciar el pago. Intenta de nuevo.")
    return RedirectResponse(r.json()["data"]["attributes"]["url"], 303)

@app.post("/alumni/activar")
def alumni_activate(request: Request):
    """Renovacion alumni $10/mes: reactiva el curso y el menu de referidos para quien completo el curso."""
    u = current_user(request)
    if not u: return RedirectResponse("/login", 303)
    if not (course_complete(u) or is_admin(u)): return RedirectResponse("/curso", 303)
    if not LS_ALUMNI_VARIANT: raise HTTPException(502, "La renovación alumni no está configurada todavía.")
    body = {"data": {"type": "checkouts", "attributes": {
        "checkout_data": {"email": u["email"], "name": u["name"], "custom": {"user_id": str(u["id"]), "kind": "alumni"}},
        "product_options": {"redirect_url": f"{APP_URL}/referidos"}},
        "relationships": {"store": {"data": {"type": "stores", "id": LS_STORE}},
                          "variant": {"data": {"type": "variants", "id": LS_ALUMNI_VARIANT}}}}}
    h = {"Authorization": f"Bearer {LS_KEY}", "Accept": "application/vnd.api+json",
         "Content-Type": "application/vnd.api+json"}
    r = httpx.post("https://api.lemonsqueezy.com/v1/checkouts", json=body, headers=h, timeout=20)
    if r.status_code >= 300: raise HTTPException(502, "No se pudo iniciar el pago. Intenta de nuevo.")
    return RedirectResponse(r.json()["data"]["attributes"]["url"], 303)


@app.post("/webhooks/lemonsqueezy")
async def webhook(request: Request):
    raw = await request.body()
    good = hmac.new(LS_HOOK.encode(), raw, hashlib.sha256).hexdigest()
    if not LS_HOOK or not hmac.compare_digest(request.headers.get("X-Signature", ""), good):
        raise HTTPException(401, "firma inválida")
    p = json.loads(raw)
    ev = p["meta"]["event_name"]
    a = p["data"]["attributes"]
    uid = (p["meta"].get("custom_data") or {}).get("user_id")
    variant = str(a.get("variant_id") or "")
    is_alumni = bool(LS_ALUMNI_VARIANT) and variant == LS_ALUMNI_VARIANT

    # --- ciclo de vida de suscripciones ---
    if ev in {"subscription_created", "subscription_updated", "subscription_cancelled", "subscription_resumed",
              "subscription_expired", "subscription_paused", "subscription_unpaused"} and uid:
        with get_db() as c:
            if is_alumni:
                # la suscripcion alumni se controla solo con alumni_until; no tocamos sub_status
                pass
            else:
                c.execute("UPDATE users SET sub_status=?, ends_at=?, sub_id=? WHERE id=?",
                          (a["status"], a.get("ends_at"), str(p["data"]["id"]), int(uid)))
                c.commit()

    # --- pagos: distinguir alumni de suscripcion principal ---
    if ev == "subscription_payment_success" and uid:
        inv = str(p["data"]["id"])
        base = int(a.get("subtotal_usd") or a.get("subtotal") or 0)
        if is_alumni:
            # extiende alumni_until 30 dias desde hoy o desde el vencimiento actual, lo que sea mayor
            with get_db() as c:
                cur = c.execute("SELECT alumni_until FROM users WHERE id=?", (int(uid),)).fetchone()
                t0 = parse_dt(cur["alumni_until"]) if cur and cur["alumni_until"] else datetime.now(timezone.utc)
                base_t = max(t0, datetime.now(timezone.utc))
                c.execute("UPDATE users SET alumni_until=? WHERE id=?",
                          ((base_t + timedelta(days=30)).isoformat(timespec="seconds"), int(uid)))
                c.commit()
        else:
            # suscripcion principal: actualiza estado y genera comision de referido si corresponde
            with get_db() as c:
                c.execute("UPDATE users SET sub_status=?, ends_at=?, sub_id=? WHERE id=?",
                          (a["status"], a.get("ends_at"), str(p["data"]["id"]), int(uid)))
                u = c.execute("SELECT id, referred_by FROM users WHERE id=?", (int(uid),)).fetchone()
                if u and u["referred_by"]:
                    ref = c.execute("SELECT id FROM users WHERE ref_code=?", (u["referred_by"],)).fetchone()
                    n = c.execute("SELECT COUNT(*) FROM commissions WHERE referred_id=? AND status!='reversada'",
                                  (u["id"],)).fetchone()[0]
                    amt = min(int(REF_FIXED * 100), base * 80 // 100) if REF_FIXED > 0 else int(base * REF_PCT / 100)
                    if ref and ref["id"] != u["id"] and n < REF_MONTHS and amt > 0 and a.get("status") in (None, "paid"):
                        c.execute("INSERT OR IGNORE INTO commissions(referrer_id,referred_id,invoice_id,amount,currency,created) VALUES(?,?,?,?,?,?)",
                                  (ref["id"], u["id"], inv, amt, a.get("currency", "USD"), now()))
                c.commit()

    if ev == "subscription_payment_refunded":
        with get_db() as c:
            c.execute("UPDATE commissions SET status='reversada' WHERE invoice_id=?", (str(p["data"]["id"]),))
            c.commit()
    return {"ok": True}

if DEV:
    @app.get("/dev/activar")
    def dev_activate(request: Request):
        u = current_user(request)
        if u:
            with get_db() as c:
                c.execute("UPDATE users SET sub_status='active' WHERE id=?", (u["id"],)); c.commit()
        return RedirectResponse("/curso", 303)

    @app.get("/dev/alumni")
    def dev_alumni(request: Request):
        u = current_user(request)
        if u:
            t = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(timespec="seconds")
            with get_db() as c:
                c.execute("UPDATE users SET alumni_until=? WHERE id=?", (t, u["id"])); c.commit()
        return RedirectResponse("/referidos", 303)

    @app.get("/dev/completar")
    def dev_complete(request: Request):
        """Solo pruebas: marca todas las clases como aprobadas y redirige al certificado final."""
        u = current_user(request)
        if u:
            with get_db() as c:
                for m in CURSO:
                    for i in range(1, LESSONS_PER_MODULE + 1):
                        c.execute("INSERT OR REPLACE INTO progress(user_id,key,score,at) VALUES(?,?,?,?)",
                                  (u["id"], f"{m['n']}-{i}", 90, now()))
                c.commit()
        return RedirectResponse("/certificado/final", 303)


# ---------- curso ----------
@app.get("/curso")
def dashboard(request: Request):
    u, redir = gate(request)
    if redir: return redir
    done = done_keys(u["id"])
    adm = is_admin(u)
    mods = []
    for m in CURSO:
        n = m["n"]
        lessons = []
        for i in range(1, LESSONS_PER_MODULE + 1):
            has = lesson_data(n, i) is not None
            state = "done" if f"{n}-{i}" in done else ("open" if can_open(u, done, n, i) and has else
                    ("soon" if can_open(u, done, n, i) and not has else "locked"))
            title = m["lessons"][i - 1] if i <= len(m["lessons"]) else f"Clase {i}"
            lessons.append({"i": i, "title": title, "state": state})
        mods.append({**m, "open": adm or module_open(done, n), "done": module_done(done, n),
                     "count": sum(1 for x in lessons if x["state"] == "done"), "lessons": lessons})
    return render(request, "curso.html", mods=mods, n=LESSONS_PER_MODULE,
                  all_done=all(x["done"] for x in mods), admin=adm, has_final_cert=bool(u["course_completed_at"]))

@app.get("/leccion/{m}/{l}")
def lesson(request: Request, m: int, l: int):
    u, redir = gate(request)
    if redir: return redir
    data = lesson_data(m, l)
    if not data or not can_open(u, done_keys(u["id"]), m, l): return RedirectResponse("/curso", 303)
    mod = CURSO[m - 1]
    with get_db() as c:
        r = c.execute("SELECT step,sent,reach,done FROM lesson_pos WHERE user_id=? AND key=?", (u["id"], f"{m}-{l}")).fetchone()
    return render(request, "leccion.html", m=m, l=l, lesson=data, mod=mod, pos=dict(r) if r else None)

@app.post("/api/posicion/{m}/{l}")
async def save_position(request: Request, m: int, l: int):
    u = current_user(request)
    if not u or not is_active(u) or not lesson_data(m, l) or not can_open(u, done_keys(u["id"]), m, l):
        raise HTTPException(403)
    try:
        b = await request.json()
        step, sent, reach = (max(0, min(int(b.get(k, 0)), 60)) for k in ("step", "sent", "reach"))
    except Exception:
        raise HTTPException(400)
    with get_db() as c:
        c.execute("INSERT OR REPLACE INTO lesson_pos VALUES(?,?,?,?,?,?,?)",
                  (u["id"], f"{m}-{l}", step, sent, reach, 1 if b.get("done") else 0, now()))
        c.commit()
    return {"ok": True}

@app.get("/api/examen/{m}/{l}")
def exam(request: Request, m: int, l: int):
    u = current_user(request)
    data = lesson_data(m, l)
    if not u or not is_active(u) or not data or not can_open(u, done_keys(u["id"]), m, l):
        raise HTTPException(403)
    qs = random.sample(data["questions"], min(EXAM_SIZE, len(data["questions"])))
    request.session[f"exam-{m}-{l}"] = [q["id"] for q in qs]
    out = [{"id": q["id"], "q": q["q"], "options": random.sample(q["options"], len(q["options"]))} for q in qs]
    return {"questions": out, "pass_pct": int(PASS_RATIO * 100)}

@app.post("/api/examen/{m}/{l}")
async def grade(request: Request, m: int, l: int):
    u = current_user(request)
    data = lesson_data(m, l)
    ids = request.session.get(f"exam-{m}-{l}")
    if not u or not is_active(u) or not data or not ids or not can_open(u, done_keys(u["id"]), m, l):
        raise HTTPException(403)
    answers = (await request.json()).get("answers", {})
    bank = {q["id"]: q for q in data["questions"]}
    review, ok = [], 0
    for qid in ids:
        q = bank[qid]
        good = answers.get(qid) == q["answer"]
        ok += good
        review.append({"id": qid, "correct": good, "explanation": q.get("explanation", "")})
    pct = round(ok / len(ids) * 100)
    passed = pct >= PASS_RATIO * 100
    if passed:
        with get_db() as c:
            c.execute("INSERT OR REPLACE INTO progress(user_id,key,score,at) VALUES(?,?,?,?)", (u["id"], f"{m}-{l}", pct, now()))
            c.commit()
    request.session.pop(f"exam-{m}-{l}", None)
    return {"score": pct, "passed": passed, "review": review}


# ---------- programa de referidos ----------
@app.get("/referidos")
def referrals(request: Request):
    u, redir = gate(request)
    if redir: return redir
    eligible = ref_eligible(u)
    code = u["ref_code"]
    stats, link = None, ""
    wstate, wdeadline = ref_window_state(u)
    if code:
        with get_db() as c:
            reg = c.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (code,)).fetchone()[0]
            act = c.execute("SELECT COUNT(*) FROM users WHERE referred_by=? AND sub_status IN ('active','on_trial')", (code,)).fetchone()[0]
            rows = c.execute("SELECT status, COALESCE(SUM(amount),0) s FROM commissions WHERE referrer_id=? GROUP BY status", (u["id"],)).fetchall()
        sums = {r["status"]: r["s"] for r in rows}
        stats = {"reg": reg, "act": act, "pend": sums.get("pendiente", 0), "paid": sums.get("pagada", 0)}
        link = f"{APP_URL}/?ref={code}"
    return render(request, "referidos.html", eligible=eligible, code=code, stats=stats, link=link,
                  wstate=wstate, wdeadline=wdeadline, alumni_active=alumni_active(u),
                  alumni_until=u["alumni_until"], approved=len(done_keys(u["id"])),
                  total=len(CURSO) * LESSONS_PER_MODULE, alumni_variant_ok=bool(LS_ALUMNI_VARIANT))

@app.post("/referidos/activar")
def activate_referral(request: Request):
    u, redir = gate(request)
    if redir: return redir
    if (is_admin(u) or course_complete(u)) and not u["ref_code"]:
        ensure_ref_code(u)
    return RedirectResponse("/referidos", 303)

@app.get("/referidos/herramientas")
def tools(request: Request):
    u, redir = gate(request)
    if redir: return redir
    if not ref_eligible(u) or not u["ref_code"]:
        return RedirectResponse("/referidos", 303)
    ensure_ref_code(u)
    images = sorted(p.stem for p in ADS.glob("*.png")) if ADS.exists() else []
    return render(request, "herramientas.html", images=images, code=u["ref_code"],
                  link=f"{APP_URL}/?ref={u['ref_code']}")

@app.get("/referidos/imagen/{name}.png")
def referral_image(request: Request, name: str):
    u = current_user(request)
    if not u or not ref_eligible(u) or not u["ref_code"]:
        raise HTTPException(403)
    if Image is None: raise HTTPException(500, "Pillow no instalado")
    base = ADS / f"{name}.png"
    if not base.exists() or not name.replace("_", "").isalnum(): raise HTTPException(404)
    try:
        img = Image.open(base).convert("RGBA")
    except Exception:
        raise HTTPException(500)
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    W, H = img.size
    banner_h = max(160, H // 6)
    draw.rectangle([0, H - banner_h, W, H], fill=(20, 30, 40, 215))
    draw.rectangle([0, H - banner_h, W, H - banner_h + 4], fill=(242, 193, 78, 255))
    def font(path, size):
        try: return ImageFont.truetype(str(FONTS / path), size)
        except Exception: return ImageFont.load_default()
    f_label = font("DejaVuSans.ttf", max(22, W // 40))
    f_code = font("DejaVuSans-Bold.ttf", max(60, W // 14))
    f_link = font("DejaVuSans.ttf", max(24, W // 36))
    code = u["ref_code"]
    link = f"{APP_URL}/?ref={code}"
    pad = max(30, W // 30)
    y = H - banner_h + 18
    draw.text((pad, y), "ESTUDIANTE VERIFICADO", font=f_label, fill=(242, 193, 78, 255))
    draw.text((pad, y + 32), code, font=f_code, fill=(255, 255, 255, 255))
    draw.text((pad, y + 32 + f_code.size + 14), "Comparte tu enlace:", font=f_label, fill=(200, 206, 212, 255))
    draw.text((pad, y + 32 + f_code.size + 44), link, font=f_link, fill=(255, 255, 255, 255))
    out = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return Response(content=buf.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


# ---------- certificados ----------
@app.get("/certificado/{scope}")
def certificate(request: Request, scope: str):
    u, redir = gate(request)
    if redir: return redir
    done = done_keys(u["id"])
    if scope == "final":
        ok = all(module_done(done, m["n"]) for m in CURSO); title = "Curso completo de Finanzas"
    elif scope.isdigit() and 1 <= int(scope) <= len(CURSO):
        ok = module_done(done, int(scope)); title = f"Módulo {scope}: {CURSO[int(scope)-1]['title']}"
    else: raise HTTPException(404)
    if not ok: return RedirectResponse("/curso", 303)
    with get_db() as c:
        r = c.execute("SELECT * FROM certs WHERE user_id=? AND scope=?", (u["id"], scope)).fetchone()
        if not r:
            code = secrets.token_hex(5).upper()
            c.execute("INSERT INTO certs VALUES(?,?,?,?,?)", (code, u["id"], scope, u["name"], now()))
            # Al emitir el certificado FINAL por primera vez: marcar curso completo,
            # abrir la ventana gratuita de 30 dias para referir y activar el codigo.
            if scope == "final" and not u["course_completed_at"]:
                deadline = (datetime.now(timezone.utc) + timedelta(days=REF_WINDOW_DAYS)).isoformat(timespec="seconds")
                refcode = u["ref_code"] or make_ref_code(u["id"])
                c.execute("UPDATE users SET course_completed_at=?, ref_window_until=?, ref_code=? WHERE id=?",
                          (now(), deadline, refcode, u["id"]))
            c.commit()
            r = c.execute("SELECT * FROM certs WHERE code=?", (code,)).fetchone()
    return render(request, "certificado.html", cert=r, title=title, verify=f"{APP_URL}/verificar/{r['code']}")


# ---------- panel de administracion ----------
@app.get("/admin/panel")
def admin_panel(request: Request):
    u = current_user(request)
    if not admin_only(u): return RedirectResponse("/curso", 303)
    with get_db() as c:
        users = c.execute("SELECT id,name,email,country,sub_status,ends_at,alumni_until,course_completed_at,ref_window_until,ref_code,referred_by,created FROM users ORDER BY id DESC").fetchall()
        comms = c.execute("""SELECT cm.*, ru.name AS ref_name, rd.name AS referred_name
                             FROM commissions cm LEFT JOIN users ru ON ru.id=cm.referrer_id
                             LEFT JOIN users rd ON rd.id=cm.referred_id ORDER BY cm.created DESC""").fetchall()
        certs = c.execute("SELECT ce.*, us.name AS user_name FROM certs ce LEFT JOIN users us ON us.id=ce.user_id ORDER BY ce.issued DESC").fetchall()
        stats = {
            "users": c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "active": c.execute("SELECT COUNT(*) FROM users WHERE sub_status IN ('active','on_trial')").fetchone()[0],
            "alumni": c.execute("SELECT COUNT(*) FROM users WHERE alumni_until IS NOT NULL").fetchone()[0],
            "graduated": c.execute("SELECT COUNT(*) FROM users WHERE course_completed_at IS NOT NULL").fetchone()[0],
            "pend": c.execute("SELECT COALESCE(SUM(amount),0) FROM commissions WHERE status='pendiente'").fetchone()[0],
            "paid": c.execute("SELECT COALESCE(SUM(amount),0) FROM commissions WHERE status='pagada'").fetchone()[0],
        }
    return render(request, "admin_panel.html", users=users, comms=comms, certs=certs, stats=stats)

@app.post("/admin/comision/{cid}/pagar")
def admin_pay_commission(request: Request, cid: int):
    u = current_user(request)
    if not admin_only(u): raise HTTPException(403)
    with get_db() as c:
        c.execute("UPDATE commissions SET status='pagada' WHERE id=? AND status='pendiente'", (cid,))
        c.commit()
    return RedirectResponse("/admin/panel#comisiones", 303)
