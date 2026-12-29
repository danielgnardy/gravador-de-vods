"""Busca de perfis por nome nas plataformas (para o campo "Pesquisar streamers" do painel).

Kick, Twitch e YouTube têm busca de verdade. O nome digitado também entra como canal exato, sem
confirmar se existe, para poder adicionar direto.
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import quote

log = logging.getLogger("search")
_cache: dict = {}
CACHE_S = 90
SEARCHABLE = ("kick", "twitch", "youtube")
TWITCH_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"   # client id público do site twitch.tv


def _ydl():
    import yt_dlp
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "socket_timeout": 10,
                             "extract_flat": "in_playlist", "playlistend": 8, "skip_download": True})


def _open(ydl, settings, url, headers=None, data=None) -> bytes:
    from yt_dlp.networking import Request
    hdrs = {"User-Agent": settings.user_agent, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8", **(headers or {})}
    ext = {}
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        t = ImpersonateTarget("chrome")
        if ydl._impersonate_target_available(t):
            ext["impersonate"] = t
    except Exception:
        pass
    with ydl.urlopen(Request(url, data=data, headers=hdrs, extensions=ext)) as r:
        return r.read()


def _kick_item(slug, name, avatar, live, verified=False):
    return {"platform": "kick", "handle": slug, "name": name or slug, "avatar": avatar, "live": live,
            "verified": bool(verified), "url": f"https://kick.com/{slug}"}


def _kick(settings, q):
    out = []
    with _ydl() as ydl:
        # 1) busca pela API da Kick
        if not out:
            try:
                data = json.loads(_open(ydl, settings, f"https://kick.com/api/search?searched_word={quote(q)}",
                                        {"Accept": "application/json"}))
                for c in (data.get("channels") or [])[:8]:
                    user = c.get("user") or {}
                    slug = c.get("slug") or user.get("username")
                    if slug:
                        out.append(_kick_item(slug, user.get("username"), user.get("profilepic") or user.get("profile_pic"),
                                              bool(c.get("is_live") or c.get("livestream")), c.get("verified")))
            except Exception as e:
                log.info("busca kick (api) falhou: %s", str(e)[:150])
        # 2) canal com o nome exato digitado
        slug = re.sub(r"[^\w-]", "", q.lower())
        if slug and not any(r["handle"].lower() == slug for r in out):
            try:
                c = json.loads(_open(ydl, settings, f"https://kick.com/api/v2/channels/{slug}",
                                     {"Accept": "application/json"}))
                if c.get("slug"):
                    user = c.get("user") or {}
                    out.insert(0, _kick_item(c["slug"], user.get("username"), user.get("profile_pic"),
                                             bool(c.get("livestream")), c.get("verified")))
            except Exception:
                pass
    return out


def _twitch(settings, q):
    query = ('query($q:String!){searchFor(userQuery:$q,platform:"web",options:{targets:[{index:CHANNEL}]})'
             '{channels{items{login displayName profileImageURL(width:70) roles{isPartner} stream{id}}}}}')
    body = json.dumps({"query": query, "variables": {"q": q}}).encode()
    with _ydl() as ydl:
        data = json.loads(_open(ydl, settings, "https://gql.twitch.tv/gql",
                                {"Client-ID": TWITCH_CLIENT_ID, "Content-Type": "application/json"}, body))
    items = (((data.get("data") or {}).get("searchFor") or {}).get("channels") or {}).get("items") or []
    return [{"platform": "twitch", "handle": i["login"], "name": i.get("displayName") or i["login"],
             "avatar": i.get("profileImageURL"), "live": bool(i.get("stream")),
             "verified": bool((i.get("roles") or {}).get("isPartner")), "url": f"https://www.twitch.tv/{i['login']}"}
            for i in items[:8] if i and i.get("login")]


def _youtube(settings, q):
    url = f"https://www.youtube.com/results?search_query={quote(q)}&sp=EgIQAg%253D%253D"   # filtro: canais
    with _ydl() as ydl:
        info = ydl.extract_info(url, download=False) or {}
    out = []
    for e in (info.get("entries") or [])[:8]:
        if not e:
            continue
        handle = e.get("uploader_id") or e.get("channel_id") or e.get("id")
        if not handle:
            continue
        thumbs = e.get("thumbnails") or []
        av = thumbs[-1]["url"] if thumbs else None
        if av and av.startswith("//"):
            av = "https:" + av
        page = e.get("url") or (f"https://www.youtube.com/{handle}" if str(handle).startswith("@")
                                else f"https://www.youtube.com/channel/{handle}")
        out.append({"platform": "youtube", "handle": handle, "name": e.get("channel") or e.get("title") or handle,
                    "avatar": av, "live": None, "verified": bool(e.get("channel_is_verified")), "url": page})
    return out


FUNCS = {"kick": _kick, "twitch": _twitch, "youtube": _youtube}


def search(settings, q: str, platform: str = "") -> list[dict]:
    q = q.strip().lstrip("@")
    if len(q) < 2:
        return []
    key = (q.lower(), platform)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]

    plats = [platform] if platform else list(SEARCHABLE)
    results: list[dict] = []
    funcs = {p: FUNCS[p] for p in plats if p in FUNCS}
    if funcs:
        with ThreadPoolExecutor(max_workers=len(funcs)) as ex:
            futs = {ex.submit(f, settings, q): p for p, f in funcs.items()}
            done, _ = wait(futs, timeout=12)
            per = {}
            for f in done:
                try:
                    per[futs[f]] = f.result()
                except Exception as e:
                    log.info("busca %s falhou: %s", futs[f], str(e)[:200])
            for p in plats:   # mantém a ordem das plataformas
                results += per.get(p, [])

    handle = re.sub(r"\s+", "", q)
    # ao vivo primeiro, depois nome igual ao digitado
    norm = lambda v: re.sub(r"[\s._@-]", "", str(v or "").lower())
    nq = norm(q)
    # garante o perfil com o nome exato em todas as plataformas com busca
    exact_tpl = {"kick": ("{h}", "https://kick.com/{h}"), "twitch": ("{h}", "https://www.twitch.tv/{h}"),
                 "youtube": ("@{h}", "https://www.youtube.com/@{h}")}
    for p in plats:
        if p in exact_tpl and not any(r["platform"] == p and norm(r["handle"]) == nq for r in results):
            hf, uf = exact_tpl[p]
            results.append({"platform": p, "handle": hf.format(h=handle), "name": handle, "avatar": None,
                            "live": None, "verified": False, "exact": True, "url": uf.format(h=handle)})
    results.sort(key=lambda r: (norm(r["handle"]) != nq and norm(r["name"]) != nq, not r.get("live")))
    _cache[key] = (time.time(), results)
    return results


# ---------------------------------------------------------------- complemento por perfil
_enrich_cache: dict = {}


def enrich(settings, db, media, platform: str, handle: str, url: str | None = None) -> dict:
    """Busca foto do perfil e se está ao vivo para UM perfil (usado na lista de resultados)."""
    key = (platform, handle.lower())
    hit = _enrich_cache.get(key)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    t = {"id": 0, "platform": platform, "handle": handle, "url": url or None}
    out: dict = {"avatar": None, "live": None, "note": None}

    def get_avatar():
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "socket_timeout": 10}) as ydl:
            return media._avatar_url(ydl, t)

    def get_live():
        from extractors import get_extractor
        from extractors.base import LiveStatus
        ex = get_extractor(platform, settings, db.get_auth(platform))
        lt = dict(t)
        if platform == "youtube" and url and "watch" not in url:
            lt["url"] = url.rstrip("/") + "/live"       # página /live do canal
        elif platform != "youtube" and getattr(ex, "url_template", None):
            lt["url"] = None                            # usa o modelo de URL de live da plataforma
        res = ex.check_live(lt)
        if res.status == LiveStatus.ONLINE:
            return True, None
        if res.status == LiveStatus.OFFLINE:
            return False, None
        if res.status == LiveStatus.AUTH_REQUIRED:
            return None, "precisa de login (cookies)"
        return None, None

    with ThreadPoolExecutor(max_workers=2) as ex:
        fa, fl = ex.submit(get_avatar), ex.submit(get_live)
        done, _ = wait([fa, fl], timeout=15)
        if fa in done:
            try:
                av = fa.result()
                out["avatar"] = ("https:" + av) if av and av.startswith("//") else av
            except Exception as e:
                log.info("foto %s/%s falhou: %s", platform, handle, str(e)[:150])
        if fl in done:
            try:
                out["live"], out["note"] = fl.result()
            except Exception as e:
                log.info("status %s/%s falhou: %s", platform, handle, str(e)[:150])
    _enrich_cache[key] = (time.time(), out)
    return out


# ---------------------------------------------------------------- existe?
def exists(settings, db, platform: str, handle: str, url: str | None = None) -> tuple[bool | None, str]:
    """True = perfil existe, False = não existe, None = não deu para confirmar (rede, login...)."""
    h = handle.strip().lstrip("@")
    try:
        with _ydl() as ydl:
            if platform == "kick":
                m = re.search(r"kick\.com/([^/?#]+)", url or "")
                slug = (m.group(1) if m else h).lower().replace(" ", "")
                try:
                    _open(ydl, settings, f"https://kick.com/api/v2/channels/{quote(slug)}", {"Accept": "application/json"})
                    return True, ""
                except Exception as e:
                    if "404" in str(e):
                        return False, f"A Kick não encontrou o canal '{slug}'. Confira o nome no link (kick.com/nome)."
                    return None, str(e)[:120]
            if platform == "twitch":
                body = json.dumps({"query": "query($l:String!){user(login:$l){id}}", "variables": {"l": h.lower()}}).encode()
                d = json.loads(_open(ydl, settings, "https://gql.twitch.tv/gql",
                                     {"Client-ID": TWITCH_CLIENT_ID, "Content-Type": "application/json"}, body))
                if (d.get("data") or {}).get("user") is None and "errors" not in d:
                    return False, f"A Twitch não encontrou o canal '{h}'. Confira o nome no link (twitch.tv/nome)."
                return True, ""
            if platform == "youtube":
                page = url if url and "youtube.com" in url else f"https://www.youtube.com/@{h}"
                try:
                    _open(ydl, settings, page)
                    return True, ""
                except Exception as e:
                    if "404" in str(e):
                        return False, f"O YouTube não encontrou o canal @{h}. Confira o nome no link (youtube.com/@nome)."
                    return None, str(e)[:120]
    except Exception as e:
        return None, str(e)[:120]
    return None, ""
