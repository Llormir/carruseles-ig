#!/usr/bin/env python3
"""Publica automaticamente el siguiente carrusel programado en cola/ via Meta Graph API."""
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

API_VERSION = "v22.0"
MADRID_TZ = ZoneInfo("Europe/Madrid")
COLA_DIR = pathlib.Path("cola")
PUB_DIR = pathlib.Path("publicados")


def api_post(endpoint: str, params: dict, token: str) -> dict:
    url = f"https://graph.facebook.com/{API_VERSION}/{endpoint}"
    payload = dict(params)
    payload["access_token"] = token
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Error Meta POST /{endpoint} (HTTP {e.code}): {body}") from e
    if "error" in res:
        raise RuntimeError(f"Error Meta POST /{endpoint}: {res['error']}")
    return res


def api_get(endpoint: str, query: dict, token: str) -> dict:
    q = dict(query)
    q["access_token"] = token
    url = f"https://graph.facebook.com/{API_VERSION}/{endpoint}?{urllib.parse.urlencode(q)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Error Meta GET /{endpoint} (HTTP {e.code}): {body}") from e
    if "error" in res:
        raise RuntimeError(f"Error Meta GET /{endpoint}: {res['error']}")
    return res


def wait_container(container_id: str, label: str, token: str) -> None:
    for _ in range(30):
        st = api_get(container_id, {"fields": "status_code,status"}, token)
        code = st.get("status_code", "")
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Contenedor {label} ({container_id}) fallo: {st}")
        time.sleep(2)
    raise RuntimeError(f"Timeout esperando contenedor {label} ({container_id})")


def main() -> None:
    now_madrid = datetime.datetime.now(MADRID_TZ)
    event_name = os.environ.get("GITHUB_EVENT_NAME", "manual")
    force_publish = os.environ.get("FORCE_PUBLISH", "false").lower() == "true"

    print(f"Hora actual Madrid: {now_madrid.strftime('%Y-%m-%d %H:%M %Z')} | Evento: {event_name}")

    # Gestion automatica de horario invierno/verano y tolerancia a retrasos del cron de GitHub Actions:
    # Solo salta si todavia no han llegado las 13:15 en Madrid (el disparador de la estacion contraria).
    # Si GitHub retrasa el cron mas alla de las 13:59, publica igualmente en cuanto arranca sin duplicar
    # porque cada archivo publicado se mueve inmediatamente de cola/ a publicados/.
    if event_name == "schedule" and (now_madrid.hour, now_madrid.minute) < (13, 15):
        print(f"Aun no son las 13:15 en Madrid ({now_madrid.strftime('%H:%M')}); esperando al siguiente disparador.")
        return

    raw_token = os.environ.get("IG_ACCESS_TOKEN", "")
    raw_uid = os.environ.get("IG_USER_ID", "")
    # Extraer solo el valor limpio incluso si se pegaron varias lineas de .env_instagram
    token_lines = [ln.strip() for ln in raw_token.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    token = ""
    for ln in token_lines:
        if ln.startswith("IG_ACCESS_TOKEN="):
            token = ln.split("=", 1)[1].strip()
            break
        if ln.startswith("EAA"):
            token = ln
            break
    if not token and token_lines:
        token = token_lines[0]
    token = token.split("IG_USER_ID=")[0].strip("\"' \t\r\n")

    uid_lines = [ln.strip() for ln in raw_uid.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    ig_user_id = ""
    for ln in uid_lines:
        if ln.startswith("IG_USER_ID="):
            ig_user_id = ln.split("=", 1)[1].strip()
            break
        if ln.isdigit():
            ig_user_id = ln
            break
    if not ig_user_id and uid_lines:
        ig_user_id = uid_lines[0]
    ig_user_id = ig_user_id.strip("\"' \t\r\n")

    if ig_user_id.startswith("EAA") and token.isdigit():
        print("Aviso: IG_ACCESS_TOKEN e IG_USER_ID estaban intercambiados en Secrets; corrigiendo automaticamente.")
        token, ig_user_id = ig_user_id, token
    print(f"Check Secrets -> IG_USER_ID ok={ig_user_id.isdigit()} (len={len(ig_user_id)}) | TOKEN empieza_EAA={token.startswith('EAA')} (len={len(token)})")
    if not token or not ig_user_id:
        raise RuntimeError("Faltan IG_ACCESS_TOKEN o IG_USER_ID en GitHub Secrets.")

    today_str = now_madrid.strftime("%Y-%m-%d")
    candidates = sorted(COLA_DIR.glob("*.json"))
    due_file = None
    due_data = None

    for path in candidates:
        data = json.loads(path.read_text(encoding="utf-8"))
        pub_date = data.get("publish_date", "9999-12-31")
        if force_publish or pub_date <= today_str:
            due_file = path
            due_data = data
            break

    if not due_file:
        print(f"No hay ningun carrusel programado para hoy ({today_str}) o fechas anteriores.")
        return

    urls = due_data.get("image_urls", [])
    caption = due_data.get("caption", "")
    if not (2 <= len(urls) <= 10):
        raise RuntimeError(f"{due_file.name}: se requieren 2-10 imagenes (hay {len(urls)})")
    if len(caption) > 2200:
        raise RuntimeError(f"{due_file.name}: caption supera 2200 caracteres ({len(caption)})")

    print(f"Publicando carrusel: {due_file.name} ({len(urls)} slides, copy {len(caption)} chars)")

    child_ids = []
    for idx, img_url in enumerate(urls, start=1):
        res = api_post(
            f"{ig_user_id}/media",
            {"image_url": img_url, "is_carousel_item": "true"},
            token,
        )
        cid = res["id"]
        print(f"  Slide {idx}/{len(urls)} -> contenedor {cid} OK")
        child_ids.append(cid)

    for idx, cid in enumerate(child_ids, start=1):
        wait_container(cid, f"slide {idx}", token)
    print("Todas las diapositivas listas (FINISHED).")

    parent = api_post(
        f"{ig_user_id}/media",
        {
            "media_type": "CAROUSEL",
            "children": ",".join(child_ids),
            "caption": caption,
        },
        token,
    )
    parent_id = parent["id"]
    print(f"Contenedor CAROUSEL creado: {parent_id}")
    wait_container(parent_id, "carrusel", token)

    pub = api_post(f"{ig_user_id}/media_publish", {"creation_id": parent_id}, token)
    media_id = pub["id"]
    info = api_get(media_id, {"fields": "id,permalink,timestamp"}, token)
    permalink = info.get("permalink", "")
    print(f"PUBLICADO OK -> media_id={media_id} | {permalink}")

    PUB_DIR.mkdir(parents=True, exist_ok=True)
    due_data["published_at"] = now_madrid.isoformat()
    due_data["media_id"] = media_id
    due_data["permalink"] = permalink
    dest = PUB_DIR / due_file.name
    dest.write_text(json.dumps(due_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    due_file.unlink()
    print(f"Movido a {dest}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
