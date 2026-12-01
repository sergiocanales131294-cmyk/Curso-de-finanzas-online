# Aula de Finanzas

Plataforma web SaaS para vender un curso online de finanzas por suscripción mensual ($29 USD/mes),
con programa de referidos, renovación alumni ($10/mes) y certificados verificables.

## Stack
- **Backend**: FastAPI (Python 3.12), `app/main.py`
- **DB**: SQLite en volumen persistente (`/data/aula.db`)
- **Plantillas**: Jinja2 (`app/templates/`)
- **Frontend**: HTML/CSS/JS vanilla, avatar SVG parlante
- **Pagos**: Lemon Squeezy (webhook con verificación HMAC-SHA256)

## Desplegar en Fly.io (gratis)

### 1. Subir a GitHub
```bash
# En la carpeta de este proyecto:
git init
git add .
git commit -m "Aula de Finanzas - Fly.io ready"
git branch -M main
git remote add origin https://github.com/TU_USUARIO/aula-finanzas.git
git push -u origin main
```

### 2. Desplegar (desde GitHub Codespaces o terminal local)
```bash
# Instalar flyctl una sola vez:
curl -L https://fly.io/install.sh | sh
fly auth login

# Lanzar:
cd ruta/al/proyecto
fly launch --no-deploy     # responde NO a "overwrite fly.toml"
fly volumes create aula_data --size 1
fly deploy
```

### 3. Configurar secretos
```bash
fly secrets set SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
fly secrets set ADMIN_EMAILS=tu@email.com
fly secrets set APP_URL=https://aula-finanzas-xxxx.fly.dev
fly secrets set LEMON_SQUEEZY_API_KEY=...
fly secrets set LEMON_SQUEEZY_STORE_ID=...
fly secrets set LEMON_SQUEEZY_VARIANT_ID=...
fly secrets set LEMON_SQUEEZY_ALUMNI_VARIANT_ID=...
fly secrets set LEMON_SQUEEZY_WEBHOOK_SECRET=...
fly secrets set CONTACT_EMAIL=soporte@tudominio.com
fly secrets set HTTPS_ONLY=1
```

### 4. Conectar dominio .com propio (opcional)
```bash
fly certs add tudominio.com
fly certs add www.tudominio.com
# Sigue las instrucciones para agregar registros DNS A y CNAME en tu proveedor
```

## Editar el código desde el navegador

1. Abre el repo en GitHub (github.com/TU_USUARIO/aula-finanzas)
2. Pulsa la tecla `.` (punto) → se abre VS Code web
3. Edita archivos, commit & push
4. Fly.io redeployea automáticamente en 3 minutos

## Desarrollo local

```bash
pip install -r requirements.txt
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
export DB_PATH=aula.db   # SQLite local en lugar de /data
export DEV_MODE=1        # activa /dev/activar para test sin pagar
uvicorn app.main:app --reload
# → http://localhost:8000
```

## Estructura
```
aula/
├── app/
│   ├── __init__.py         # paquete Python
│   ├── main.py             # FastAPI app, todas las rutas
│   ├── db.py               # wrapper SQLite (local o volumen persistente)
│   ├── schema.sql           # schema idempotente (CREATE TABLE IF NOT EXISTS)
│   ├── content/             # 100 lecciones en JSON (10 módulos × 10)
│   ├── static/             # CSS, JS, fonts, imágenes de marketing
│   └── templates/          # 14 plantillas Jinja2
├── Dockerfile
├── fly.toml
├── requirements.txt
└── .env.example            # plantilla de variables de entorno
```

## Variables de entorno
Ver `.env.example` para la lista completa. Las críticas:
- `SECRET_KEY`: firma sesiones (genera con `secrets.token_hex(32)`)
- `DB_PATH`: SQLite path (`/data/aula.db` en Fly, `aula.db` en local)
- `LEMONSQUEEZY_*`: credenciales de Lemon Squeezy
- `ADMIN_EMAILS`: correos con acceso al panel admin

## Costo
- **Hosting Fly.io**: $0/mes (plan Hobby, 1 VM 256MB + 1GB volumen)
- **Dominio .com**: ~$9-10/año (Namecheap, Cloudflare, Porkbun)
- **Lemon Squeezy**: comisión por transacción (5% + $0.50)
- **Total**: $0/mes hosting + ~$0.75/mes dominio + comisiones solo si vendes
