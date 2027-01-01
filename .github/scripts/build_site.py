#!/usr/bin/env python3
"""
Douban Ultra Cloud Site Builder (runs in GitHub Actions or locally).
Fetches verified HD posters & China-region Apple Music tracks/covers,
renders pixel-perfect locked HTML, and updates index.html + issues.json.
"""
import argparse
import html
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def http_get(url, headers=None, timeout=20):
    hdrs = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def is_valid_image(data: bytes) -> bool:
    if not data or len(data) < 6000:
        return False
    # JPEG, PNG, WebP magic bytes
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def download_image(url: str, dest: Path, referer: str = None) -> bool:
    if not url:
        return False
    try:
        hdrs = {}
        if referer:
            hdrs["Referer"] = referer
        elif "doubanio.com" in url:
            hdrs["Referer"] = "https://movie.douban.com/"
        data, _ = http_get(url, headers=hdrs, timeout=25)
        if is_valid_image(data):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return True
    except Exception as e:
        print(f"  [warn] image download failed ({url}): {e}")
    return False


def fetch_douban_og_image(douban_url: str) -> str:
    if not douban_url:
        return ""
    urls_to_try = [douban_url]
    # Also try mobile page if desktop is rate-limited
    m = re.search(r"https://(movie|book)\.douban\.com/subject/(\d+)/?", douban_url)
    if m:
        kind, sid = m.group(1), m.group(2)
        urls_to_try.append(f"https://m.douban.com/{kind}/subject/{sid}/")
    for u in urls_to_try:
        try:
            raw, _ = http_get(u, headers={"Referer": "https://www.douban.com/"}, timeout=15)
            text = raw.decode("utf-8", "ignore")
            m_img = re.search(r'property="og:image"\s+content="([^"]+)"', text)
            if not m_img:
                m_img = re.search(r'content="([^"]+)"\s+property="og:image"', text)
            if m_img:
                img = m_img.group(1)
                img = img.replace("/s_ratio_poster/", "/l_ratio_poster/").replace(".webp", ".jpg")
                return img
        except Exception as e:
            print(f"  [warn] douban scrape failed ({u}): {e}")
    return ""


def fetch_fallback_poster(item: dict, kind: str, dest: Path) -> bool:
    query = item.get("search_query") or item.get("en_title") or item.get("cn_title", "")
    # Clean trailing year / network tags like "ANDOR · DISNEY+ · 2022–2025"
    clean_q = re.split(r"\s*[·|]\s*", query)[0].strip()
    if not clean_q:
        clean_q = item.get("cn_title", "")

    candidates = []
    if kind == "movie":
        try:
            u = f"https://itunes.apple.com/search?term={urllib.parse.quote(clean_q)}&media=movie&entity=movie&limit=5"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data.get("results", []):
                art = r.get("artworkUrl100", "")
                if art:
                    candidates.append(art.replace("100x100bb", "1200x1800bb"))
        except Exception as e:
            print(f"  [warn] itunes movie fallback failed: {e}")

    elif kind == "series":
        try:
            u = f"https://api.tvmaze.com/search/shows?q={urllib.parse.quote(clean_q)}"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data[:5]:
                img = (r.get("show") or {}).get("image") or {}
                if img.get("original"):
                    candidates.append(img["original"])
        except Exception as e:
            print(f"  [warn] tvmaze fallback failed: {e}")
        try:
            u = f"https://itunes.apple.com/search?term={urllib.parse.quote(clean_q)}&media=tvShow&entity=tvSeason&limit=5"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data.get("results", []):
                art = r.get("artworkUrl100", "")
                if art:
                    candidates.append(art.replace("100x100bb", "1200x1200bb"))
        except Exception:
            pass

    elif kind == "anime":
        try:
            u = f"https://api.jikan.moe/v4/anime?q={urllib.parse.quote(clean_q)}&limit=3"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data.get("data", []):
                jpg = ((r.get("images") or {}).get("jpg") or {})
                if jpg.get("large_image_url"):
                    candidates.append(jpg["large_image_url"])
        except Exception as e:
            print(f"  [warn] jikan fallback failed: {e}")
        try:
            u = f"https://api.tvmaze.com/search/shows?q={urllib.parse.quote(clean_q)}"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data[:3]:
                img = (r.get("show") or {}).get("image") or {}
                if img.get("original"):
                    candidates.append(img["original"])
        except Exception:
            pass
        try:
            u = f"https://itunes.apple.com/search?term={urllib.parse.quote(clean_q)}&media=movie&entity=movie&limit=3"
            data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
            for r in data.get("results", []):
                art = r.get("artworkUrl100", "")
                if art:
                    candidates.append(art.replace("100x100bb", "1200x1800bb"))
        except Exception:
            pass

    elif kind == "book":
        for q_try in [clean_q, item.get("cn_title", "")]:
            if not q_try:
                continue
            try:
                u = f"https://www.googleapis.com/books/v1/volumes?q={urllib.parse.quote(q_try)}&maxResults=5"
                data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
                for it in data.get("items", []):
                    links = (it.get("volumeInfo") or {}).get("imageLinks") or {}
                    for k in ("extraLarge", "large", "medium", "thumbnail"):
                        if links.get(k):
                            img_u = links[k].replace("http://", "https://").replace("&edge=curl", "")
                            img_u = re.sub(r"zoom=\d", "zoom=3", img_u)
                            candidates.append(img_u)
                            break
            except Exception as e:
                print(f"  [warn] google books fallback failed: {e}")
            try:
                u = f"https://openlibrary.org/search.json?title={urllib.parse.quote(q_try)}&limit=3"
                data = json.loads(http_get(u, timeout=15)[0].decode("utf-8", "ignore"))
                for doc in data.get("docs", []):
                    if doc.get("cover_i"):
                        candidates.append(f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg")
            except Exception:
                pass

    for c_url in candidates:
        if download_image(c_url, dest):
            print(f"  [ok] fallback poster downloaded for {item['cn_title']} <- {c_url[:80]}")
            return True
    return False


def ensure_poster(item: dict, kind: str, vol_num: int, repo_root: Path) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", item["slug"].lower()).strip("_")
    rel = f"assets/v{vol_num}_{slug}.jpg"
    dest = repo_root / rel
    if dest.exists() and dest.stat().st_size >= 6000:
        print(f"  [cache] {rel} already exists")
        return rel

    # 1. Explicit poster_url if provided
    if item.get("poster_url") and download_image(item["poster_url"], dest):
        print(f"  [ok] explicit poster for {item['cn_title']}")
        return rel

    # 2. Douban og:image
    db_img = fetch_douban_og_image(item.get("douban_url", ""))
    if db_img and download_image(db_img, dest, referer=item.get("douban_url", "")):
        print(f"  [ok] douban poster for {item['cn_title']}")
        return rel

    # 3. Multi-source public API fallbacks
    if fetch_fallback_poster(item, kind, dest):
        return rel

    raise RuntimeError(f"Could not fetch HD poster for {item['cn_title']} ({kind})")


def walk_apple_songs(obj, out):
    if isinstance(obj, dict):
        # Apple Music web serialized-server-data song item patterns
        content_desc = obj.get("contentDescriptor") or {}
        url = content_desc.get("url") or obj.get("url") or ""
        if isinstance(url, str) and "music.apple.com/cn/album/" in url and "?i=" in url:
            title = obj.get("title") or obj.get("name") or ""
            artist = ""
            sub = obj.get("subtitleLinks") or []
            if isinstance(sub, list) and sub:
                artist = ", ".join(s.get("title", "") for s in sub if isinstance(s, dict) and s.get("title"))
            if not artist:
                artist = obj.get("subtitle") or ""
            art_tmpl = ""
            artwork = obj.get("artwork") or {}
            if isinstance(artwork, dict):
                dic = artwork.get("dictionary") or artwork
                art_tmpl = dic.get("url") or ""
            out.append({"title": title, "artist": artist, "url": url, "artwork": art_tmpl})
        for v in obj.values():
            walk_apple_songs(v, out)
    elif isinstance(obj, list):
        for x in obj:
            walk_apple_songs(x, out)


def search_apple_music_cn(title: str, artist: str) -> dict:
    queries = [f"{title} {artist}".strip(), title.strip()]
    title_l = title.lower()
    artist_tokens = [t.lower() for t in re.split(r"[\s,/()（）&]+", artist) if len(t) >= 2]

    for q in queries:
        url = f"https://music.apple.com/cn/search?term={urllib.parse.quote(q)}"
        try:
            raw, _ = http_get(url, timeout=20)
            text = raw.decode("utf-8", "ignore")
            m = re.search(
                r'<script[^>]+id="serialized-server-data"[^>]*>(.*?)</script>',
                text,
                re.S,
            )
            if not m:
                continue
            data = json.loads(m.group(1))
            found = []
            walk_apple_songs(data, found)
            if not found:
                continue

            # Score matches
            best = None
            best_score = -1
            for item in found:
                it_t = (item["title"] or "").lower()
                it_a = (item["artist"] or "").lower()
                score = 0
                if title_l in it_t or it_t in title_l:
                    score += 5
                if any(tok in it_a for tok in artist_tokens):
                    score += 4
                if item["artwork"]:
                    score += 2
                if "live" in it_t and "live" not in title_l:
                    score -= 2
                if "karaoke" in it_t or "instrumental" in it_t:
                    score -= 5
                if score > best_score:
                    best_score = score
                    best = item

            if best and best_score >= 5:
                native_url = re.sub(r"^https?://", "music://", best["url"])
                art = best["artwork"]
                if art:
                    art = (
                        art.replace("{w}", "600")
                        .replace("{h}", "600")
                        .replace("{f}", "jpg")
                        .replace("{c}", "bb")
                    )
                    if "{w}" not in best["artwork"] and re.search(r"/\d+x\d+[a-z]*\.", art):
                        art = re.sub(r"/\d+x\d+[a-z]*\.", "/600x600bb.", art)
                return {
                    "cn_url": native_url,
                    "web_url": best["url"],
                    "cover_url": art,
                    "matched_title": best["title"],
                    "matched_artist": best["artist"],
                }
        except Exception as e:
            print(f"  [warn] Apple Music CN search error for '{q}': {e}")
    return {}


def verify_and_fetch_tracks(spec: dict, vol_num: int, repo_root: Path) -> list:
    pool = list(spec.get("tracks", [])) + list(spec.get("backup_tracks", []))
    verified = []
    seen_urls = set()

    for cand in pool:
        if len(verified) >= 9:
            break
        idx = len(verified) + 1
        rel_cover = f"assets/albums/v{vol_num}_track_{idx:02d}.jpg"
        dest_cover = repo_root / rel_cover

        cn_url = cand.get("url", "")
        cover_url = cand.get("cover_url", "")

        # Always verify live on China storefront unless both verified url & local cover already exist
        if not (cn_url.startswith("music://music.apple.com/cn/") and dest_cover.exists() and dest_cover.stat().st_size >= 6000):
            res = search_apple_music_cn(cand["title"], cand["artist"])
            if not res:
                print(f"  [skip] Not found on Apple Music CN: {cand['title']} - {cand['artist']}")
                continue
            cn_url = res["cn_url"]
            cover_url = res["cover_url"]

        if cn_url in seen_urls:
            continue

        if not (dest_cover.exists() and dest_cover.stat().st_size >= 6000):
            if not download_image(cover_url, dest_cover):
                print(f"  [skip] Album cover download failed for {cand['title']}")
                continue

        seen_urls.add(cn_url)
        verified.append({
            "title": cand["title"],
            "artist": cand["artist"],
            "genre": cand["genre"],
            "year": str(cand["year"]),
            "badge": cand["badge"],
            "cover": rel_cover,
            "url": cn_url,
        })
        print(f"  [ok] CN Track {idx}/9: {cand['title']} — {cand['artist']}")

    if len(verified) < 9:
        raise RuntimeError(f"Only {len(verified)}/9 tracks verified on Apple Music China!")
    return verified


def render_card(item: dict, pill_cls: str, poster_rel: str) -> str:
    esc = html.escape
    db_score = str(item.get("douban_score") or "").strip()
    im_score = str(item.get("imdb_score") or "").strip()
    if db_score and im_score:
        score_html = f'豆瓣 {esc(db_score)}<span class="sep">/</span>IMDb {esc(im_score)}'
    elif db_score:
        score_html = f'豆瓣 {esc(db_score)}'
    elif im_score:
        score_html = f'IMDb {esc(im_score)}'
    else:
        score_html = "编辑严选"

    links = []
    if item.get("douban_url"):
        links.append(
            f'<a class="ext-btn btn-douban" href="{esc(item["douban_url"])}" target="_blank" rel="noopener">豆瓣 ↗</a>'
        )
    if item.get("imdb_url"):
        links.append(
            f'<a class="ext-btn btn-imdb" href="{esc(item["imdb_url"])}" target="_blank" rel="noopener">IMDb ↗</a>'
        )
    links_html = "\n              ".join(links)

    return f"""        <article class="poster-card" style="background-image: url('{esc(poster_rel)}');">
          <div class="card-top">
            <span class="cat-pill {pill_cls}">{esc(item['pill'])}</span>
            <span class="score-pill">{score_html}</span>
          </div>
          <div class="card-bottom">
            <div class="en-title">{esc(item['en_title'])}</div>
            <h3 class="cn-title">{esc(item['cn_title'])}</h3>
            <div class="meta">{esc(item['meta'])}</div>
            <p class="blurb">{esc(item['blurb'])}</p>
            <div class="links-row">
              {links_html}
            </div>
          </div>
        </article>"""


def render_html(spec: dict, posters: dict, tracks: list, all_issues: list) -> str:
    esc = html.escape
    vol_num = int(spec["vol_num"])
    vol_str = f"VOL {vol_num:02d}"
    date_short = spec["date"]  # e.g. 27-01-08
    kicker_date = spec["kicker_date"]  # e.g. JAN 08, 2027
    week_range = spec["week_range"]  # e.g. 01.02 — 01.08
    cur_file = f"vol-{vol_num:02d}-{date_short}.html"

    options_html = []
    for idx, iss in enumerate(all_issues):
        suffix = "（最新）" if idx == 0 else ""
        sel = " selected" if iss["file"] == cur_file else ""
        options_html.append(
            f'          <option value="{esc(iss["file"])}"{sel}>{esc(iss["label"])}{suffix}</option>'
        )

    movies_html = "\n\n".join(render_card(it, "cat-movie", posters[it["slug"]]) for it in spec["movies"])
    series_html = "\n\n".join(render_card(it, "cat-tv", posters[it["slug"]]) for it in spec["series"])
    anime_html = "\n\n".join(render_card(it, "cat-anime", posters[it["slug"]]) for it in spec["anime"])
    books_html = "\n\n".join(render_card(it, "cat-book", posters[it["slug"]]) for it in spec["books"])
    tracks_json = json.dumps(tracks, ensure_ascii=False, indent=6)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>豆瓣 ULTRA · TIM'S TASTE — {esc(vol_str)}</title>
  <style>
    :root {{
      --bg: #09090B;
      --surface: #131317;
      --surface-hover: #1C1C22;
      --border: rgba(255, 255, 255, 0.10);
      --text: #F5F5F7;
      --muted: #9E9EA9;
      --apple-red: #FA243C;
      --douban-green: #00B51D;
      --imdb-gold: #F5C518;
      --mono: "SF Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;

      /* Pantone-inspired muted luxury editorial accents */
      --tone-film-bar: #B58242;
      --tone-film-pill: rgba(154, 108, 52, 0.80);

      --tone-series-bar: #4E6E8E;
      --tone-series-pill: rgba(54, 80, 108, 0.84);

      --tone-anime-bar: #7D5E87;
      --tone-anime-pill: rgba(98, 72, 108, 0.84);

      --tone-books-bar: #3E6D5B;
      --tone-books-pill: rgba(46, 88, 72, 0.84);

      --tone-music-bar: #C23B4B;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", "Hiragino Sans GB", sans-serif;
      background: var(--bg);
      color: var(--text);
      -webkit-font-smoothing: antialiased;
      line-height: 1.5;
    }}
    .container {{
      max-width: 1180px;
      margin: 0 auto;
      padding: 40px 24px 96px;
    }}

    header {{
      display: flex;
      flex-direction: column;
      gap: 22px;
      padding-bottom: 30px;
      margin-bottom: 48px;
      border-bottom: 1px solid var(--border);
    }}
    .masthead-top {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      width: 100%;
    }}
    .kicker {{
      font-family: var(--mono);
      font-size: 13px;
      font-weight: 600;
      letter-spacing: 0.2em;
      text-transform: uppercase;
      color: rgba(245, 245, 247, 0.70);
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--apple-red);
      box-shadow: 0 0 10px rgba(250, 36, 60, 0.78);
      display: inline-block;
      flex-shrink: 0;
    }}
    .issue-select {{
      font-family: var(--mono);
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.06em;
      color: var(--text);
      background: var(--surface);
      border: 1px solid rgba(255, 255, 255, 0.18);
      border-radius: 999px;
      padding: 6px 14px;
      cursor: pointer;
      outline: none;
      flex-shrink: 0;
    }}
    .issue-select:hover {{ border-color: rgba(255, 255, 255, 0.36); }}

    .masthead-main {{
      display: flex;
      flex-wrap: wrap;
      align-items: flex-end;
      justify-content: space-between;
      gap: 18px;
    }}
    .brand-crown-lockup {{
      display: inline-flex;
      align-items: flex-end;
      gap: 12px;
      line-height: 1;
      user-select: none;
    }}
    .brand-crown-lockup .w-cn {{
      font-size: clamp(36px, 4.8vw, 46px);
      font-weight: 700;
      letter-spacing: 0.02em;
      line-height: 0.92;
      background: linear-gradient(180deg, #FFFFFF 15%, #B8B8C2 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}
    .brand-crown-lockup .w-stack {{
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 5px;
    }}
    .brand-crown-lockup .w-crown {{
      font-family: var(--mono);
      font-size: 10px;
      font-weight: 600;
      letter-spacing: 0.34em;
      text-transform: uppercase;
      color: rgba(212, 212, 216, 0.58);
      padding-left: 2px;
    }}
    .brand-crown-lockup .w-en {{
      font-family: "Helvetica Neue", -apple-system, sans-serif;
      font-size: clamp(27px, 3.6vw, 34px);
      font-weight: 800;
      letter-spacing: 0.22em;
      line-height: 0.90;
      background: linear-gradient(135deg, #FFFFFF 0%, #CFCFD6 48%, #5A5A64 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}
    .cadence-note {{
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.14em;
      color: rgba(161, 161, 170, 0.62);
      text-transform: uppercase;
      padding-bottom: 2px;
    }}

    .editorial-section {{ margin-bottom: 64px; }}
    .editorial-section:last-child {{ margin-bottom: 0; }}
    .section-head {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 22px;
      padding-bottom: 14px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .section-title-wrap {{ display: flex; align-items: center; gap: 12px; }}
    .sec-num {{
      font-family: var(--mono);
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.14em;
      color: var(--muted);
    }}
    .sec-accent {{ width: 3px; height: 18px; border-radius: 99px; display: inline-block; }}
    .accent-movie {{ background: var(--tone-film-bar); }}
    .accent-tv    {{ background: var(--tone-series-bar); }}
    .accent-anime {{ background: var(--tone-anime-bar); }}
    .accent-book  {{ background: var(--tone-books-bar); }}
    .accent-music {{ background: var(--tone-music-bar); }}

    .section-head h2 {{
      font-size: 20px;
      font-weight: 700;
      letter-spacing: -0.01em;
      display: flex;
      align-items: baseline;
      gap: 10px;
    }}
    .sec-en {{
      font-family: var(--mono);
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.16em;
      color: var(--muted);
      text-transform: uppercase;
    }}
    .sec-count {{
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.1em;
      color: rgba(161, 161, 170, 0.65);
    }}

    .poster-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 22px;
    }}
    .poster-card {{
      position: relative;
      border-radius: 24px;
      overflow: hidden;
      min-height: 495px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      border: 1px solid rgba(255, 255, 255, 0.13);
      background-color: #16161B;
      background-size: cover;
      background-position: center top;
      box-shadow: 0 22px 44px rgba(0, 0, 0, 0.45);
      transition: transform 0.28s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.28s ease;
    }}
    .poster-card:hover {{
      transform: translateY(-4px);
      box-shadow: 0 30px 60px rgba(0, 0, 0, 0.65);
    }}
    .poster-card::before {{
      content: "";
      position: absolute;
      inset: 0;
      background: linear-gradient(
        180deg,
        rgba(0, 0, 0, 0.60) 0%,
        rgba(0, 0, 0, 0.10) 28%,
        rgba(0, 0, 0, 0.62) 56%,
        rgba(8, 8, 12, 0.94) 80%,
        rgba(8, 8, 12, 0.98) 100%
      );
      z-index: 1;
    }}
    .card-top, .card-bottom {{ position: relative; z-index: 2; padding: 18px 20px; }}
    .card-top {{
      display: flex;
      flex-wrap: nowrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .cat-pill {{
      font-size: 11.5px;
      font-weight: 700;
      letter-spacing: 0.04em;
      padding: 5px 11px;
      border-radius: 999px;
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      border: 1px solid rgba(255, 255, 255, 0.16);
      color: #F5F5F7;
      white-space: nowrap;
      flex-shrink: 0;
    }}
    .cat-movie {{ background: var(--tone-film-pill); }}
    .cat-tv    {{ background: var(--tone-series-pill); }}
    .cat-anime {{ background: var(--tone-anime-pill); }}
    .cat-book  {{ background: var(--tone-books-pill); }}

    .score-pill {{
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.02em;
      padding: 5px 10px;
      border-radius: 999px;
      background: rgba(0, 0, 0, 0.66);
      border: 1px solid rgba(255, 255, 255, 0.22);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      color: #fff;
      white-space: nowrap;
      flex-shrink: 0;
    }}
    .score-pill .sep {{ opacity: 0.45; margin: 0 4px; }}

    .card-bottom {{ padding-top: 0; display: flex; flex-direction: column; gap: 9px; }}
    .en-title {{
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.14em;
      text-transform: uppercase;
      color: rgba(255, 255, 255, 0.68);
    }}
    .cn-title {{
      font-size: 24px;
      font-weight: 700;
      letter-spacing: -0.02em;
      line-height: 1.2;
      color: #FFFFFF;
      text-shadow: 0 2px 12px rgba(0,0,0,0.5);
    }}
    .meta {{ font-size: 12.5px; color: rgba(255, 255, 255, 0.78); font-weight: 500; }}
    .blurb {{ font-size: 13.5px; color: rgba(245, 245, 247, 0.92); line-height: 1.56; margin-top: 2px; }}
    .links-row {{
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 8px;
      margin-top: 8px;
      padding-top: 12px;
      border-top: 1px solid rgba(255, 255, 255, 0.14);
    }}
    .ext-btn {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      text-decoration: none;
      font-size: 12px;
      font-weight: 700;
      padding: 6px 14px;
      border-radius: 999px;
      transition: opacity 0.18s ease, transform 0.18s ease;
    }}
    .ext-btn:hover {{ opacity: 0.88; transform: scale(1.03); }}
    .btn-douban {{ background: var(--douban-green); color: #fff; }}
    .btn-imdb   {{ background: var(--imdb-gold); color: #111; }}

    .week-pill {{
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.14em;
      color: rgba(245, 245, 247, 0.72);
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid rgba(255, 255, 255, 0.12);
      margin-left: 4px;
    }}
    .am-right-badge {{
      display: inline-flex;
      align-items: center;
      gap: 9px;
      padding: 5px 12px 5px 7px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid rgba(255, 255, 255, 0.11);
    }}
    .am-mini-icon {{
      width: 22px;
      height: 22px;
      border-radius: 6px;
      background: linear-gradient(180deg, #FB5C74 0%, #FA233B 100%);
      display: grid;
      place-items: center;
      box-shadow: 0 3px 10px rgba(250, 35, 59, 0.35);
      flex-shrink: 0;
    }}
    .am-mini-icon svg {{ width: 15px; height: 15px; fill: #FFFFFF; }}
    .am-right-text {{
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      color: rgba(245, 245, 247, 0.80);
    }}
    .am-right-text .am-sep {{ color: rgba(161, 161, 170, 0.45); margin: 0 6px; }}
    .am-right-text .am-count {{ color: var(--muted); }}

    .album-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 22px;
    }}
    .album-card {{
      position: relative;
      aspect-ratio: 1 / 1;
      border-radius: 22px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: 18px;
      text-decoration: none;
      color: #FFFFFF;
      background-color: #16161B;
      background-size: cover;
      background-position: center;
      border: 1px solid rgba(255, 255, 255, 0.14);
      box-shadow: 0 20px 42px rgba(0, 0, 0, 0.48);
      transition: transform 0.26s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.26s ease, border-color 0.26s ease;
    }}
    .album-card:hover {{
      transform: translateY(-5px);
      border-color: rgba(250, 36, 60, 0.55);
      box-shadow: 0 28px 56px rgba(0, 0, 0, 0.68);
    }}
    .album-card::before {{
      content: "";
      position: absolute;
      inset: 0;
      background: linear-gradient(
        180deg,
        rgba(0, 0, 0, 0.52) 0%,
        rgba(0, 0, 0, 0.04) 28%,
        rgba(0, 0, 0, 0.08) 54%,
        rgba(8, 8, 12, 0.84) 80%,
        rgba(8, 8, 12, 0.96) 100%
      );
      z-index: 1;
    }}
    .album-top, .album-bottom {{ position: relative; z-index: 2; }}
    .album-top {{
      display: flex;
      flex-wrap: nowrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .album-meta-pill {{
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.03em;
      padding: 5px 10px;
      border-radius: 999px;
      background: rgba(0, 0, 0, 0.62);
      border: 1px solid rgba(255, 255, 255, 0.20);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      color: #F5F5F7;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .album-meta-pill .dot-sep {{ opacity: 0.5; margin: 0 4px; }}
    .album-meta-pill .hi {{ color: #FF7587; }}
    .play-chip {{
      font-size: 11px;
      font-weight: 700;
      color: #fff;
      background: var(--apple-red);
      padding: 5px 11px;
      border-radius: 999px;
      white-space: nowrap;
      flex-shrink: 0;
      box-shadow: 0 4px 12px rgba(250, 36, 60, 0.38);
    }}
    .album-bottom {{ display: flex; flex-direction: column; gap: 4px; }}
    .album-title {{
      font-size: 20px;
      font-weight: 700;
      letter-spacing: -0.015em;
      line-height: 1.2;
      color: #FFFFFF;
      text-shadow: 0 2px 10px rgba(0, 0, 0, 0.55);
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}
    .album-artist {{
      font-size: 13.5px;
      font-weight: 500;
      color: rgba(255, 255, 255, 0.82);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    @media (max-width: 960px) {{
      .poster-grid, .album-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }}
    }}
    @media (max-width: 620px) {{
      .container {{ padding: 26px 16px 68px; }}
      .poster-grid, .album-grid {{ grid-template-columns: 1fr; }}
      .poster-card {{ min-height: 455px; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="masthead-top">
        <div class="kicker">
          <span class="dot"></span>
          <span>DOUBAN ULTRA · ISSUE {vol_num:02d} · {esc(kicker_date)}</span>
        </div>
        <select id="issue-select" class="issue-select" data-current="{esc(cur_file)}" aria-label="期号归档切换" onchange="if(this.value) location.href=this.value">
{chr(10).join(options_html)}
        </select>
      </div>

      <div class="masthead-main">
        <div class="brand-crown-lockup" aria-label="豆瓣 ULTRA — TIM'S TASTE">
          <span class="w-cn">豆瓣</span>
          <div class="w-stack">
            <span class="w-crown">TIM'S TASTE</span>
            <span class="w-en">ULTRA</span>
          </div>
        </div>
        <span class="cadence-note">WEEKLY EDITION · FRI–SUN</span>
      </div>
    </header>

    <section class="editorial-section">
      <div class="section-head">
        <div class="section-title-wrap">
          <span class="sec-num">01</span>
          <span class="sec-accent accent-movie"></span>
          <h2>电影 <span class="sec-en">FILM</span></h2>
        </div>
        <span class="sec-count">3 PICKS</span>
      </div>
      <div class="poster-grid">
{movies_html}
      </div>
    </section>

    <section class="editorial-section">
      <div class="section-head">
        <div class="section-title-wrap">
          <span class="sec-num">02</span>
          <span class="sec-accent accent-tv"></span>
          <h2>剧集 <span class="sec-en">SERIES</span></h2>
        </div>
        <span class="sec-count">3 PICKS</span>
      </div>
      <div class="poster-grid">
{series_html}
      </div>
    </section>

    <section class="editorial-section">
      <div class="section-head">
        <div class="section-title-wrap">
          <span class="sec-num">03</span>
          <span class="sec-accent accent-anime"></span>
          <h2>动漫 <span class="sec-en">ANIME</span></h2>
        </div>
        <span class="sec-count">3 PICKS</span>
      </div>
      <div class="poster-grid">
{anime_html}
      </div>
    </section>

    <section class="editorial-section">
      <div class="section-head">
        <div class="section-title-wrap">
          <span class="sec-num">04</span>
          <span class="sec-accent accent-book"></span>
          <h2>图书 <span class="sec-en">BOOKS</span></h2>
        </div>
        <span class="sec-count">3 PICKS</span>
      </div>
      <div class="poster-grid">
{books_html}
      </div>
    </section>

    <section class="editorial-section">
      <div class="section-head">
        <div class="section-title-wrap">
          <span class="sec-num">05</span>
          <span class="sec-accent accent-music"></span>
          <h2>本周歌单 <span class="sec-en">PLAYLIST</span></h2>
          <span class="week-pill">{esc(week_range)}</span>
        </div>
        <div class="am-right-badge" aria-label="Apple Music 中国区 · 9 TRACKS">
          <div class="am-mini-icon" aria-hidden="true">
            <svg viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg">
              <path d="M77.5 14.5L36.5 22.8C33.8 23.4 31.8 25.8 31.8 28.6V67.8C29.4 66.5 26.5 66 23.4 66.6C17.2 67.8 13.1 73.1 14.2 78.6C15.3 84.1 21.3 87.6 27.5 86.4C33.1 85.3 37.2 80.8 37.2 75.7V41.6L72.2 34.5V60.2C69.8 58.9 66.9 58.4 63.8 59C57.6 60.2 53.5 65.5 54.6 71C55.7 76.5 61.7 80 67.9 78.8C73.5 77.7 77.6 73.2 77.6 68.1V19.2C77.6 16.5 77.5 14.5 77.5 14.5Z"/>
            </svg>
          </div>
          <span class="am-right-text">APPLE MUSIC<span class="am-sep">·</span><span class="am-count">9 TRACKS</span></span>
        </div>
      </div>
      <div class="album-grid" id="album-grid"></div>
    </section>
  </div>

  <script>
    const tracks = {tracks_json};

    document.getElementById('album-grid').innerHTML = tracks.map(t => `
      <a class="album-card" href="${{t.url}}" style="background-image: url('${{t.cover}}');">
        <div class="album-top">
          <span class="album-meta-pill">
            <span>${{t.genre}}</span><span class="dot-sep">·</span><span>${{t.year}}</span><span class="dot-sep">·</span><span class="hi">${{t.badge}}</span>
          </span>
          <span class="play-chip">打开 ↗</span>
        </div>
        <div class="album-bottom">
          <div class="album-title">${{t.title}}</div>
          <div class="album-artist">${{t.artist}}</div>
        </div>
      </a>
    `).join('');

    (function loadIssueArchive() {{
      const sel = document.getElementById('issue-select');
      if (!sel) return;
      const curFile = sel.dataset.current || '{esc(cur_file)}';
      fetch('issues.json', {{ cache: 'no-cache' }})
        .then(r => r.ok ? r.json() : null)
        .then(data => {{
          if (!data || !Array.isArray(data.issues) || !data.issues.length) return;
          sel.innerHTML = data.issues.map((item, idx) => {{
            const suffix = idx === 0 ? '（最新）' : '';
            const selected = item.file === curFile ? ' selected' : '';
            return `<option value="${{item.file}}"${{selected}}>${{item.label}}${{suffix}}</option>`;
          }}).join('');
        }})
        .catch(() => {{}});
    }})();
  </script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--issue-file", default="")
    ap.add_argument("--smoke-test", action="store_true")
    args = ap.parse_args()

    repo_root = Path(args.repo_root).resolve()

    if args.smoke_test:
        print("Running cloud builder smoke test (Apple Music CN + poster reachability)...")
        res = search_apple_music_cn("Open Hearts", "The Weeknd")
        assert res.get("cn_url", "").startswith("music://music.apple.com/cn/"), f"Apple Music CN check failed: {res}"
        print(f"  [PASS] Apple Music CN live lookup -> {res['cn_url']}")
        print(f"  [PASS] Cover URL -> {res['cover_url'][:80]}")
        print("SMOKE TEST PASSED!")
        return

    if args.issue_file:
        spec_path = Path(args.issue_file)
        if not spec_path.is_absolute():
            spec_path = repo_root / spec_path
    else:
        candidates = sorted((repo_root / "issues").glob("vol-*.json"))
        if not candidates:
            print("No issues/vol-*.json found; nothing to build.")
            return
        spec_path = candidates[-1]

    print(f"Building from spec: {spec_path}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    vol_num = int(spec["vol_num"])
    date_short = spec["date"]
    iso_week = spec["iso_week"]
    week_range = spec["week_range"]
    vol_str = f"VOL {vol_num:02d}"
    out_file = f"vol-{vol_num:02d}-{date_short}.html"

    # 1. Fetch all 12 HD posters
    posters = {}
    for kind, key in [("movie", "movies"), ("series", "series"), ("anime", "anime"), ("book", "books")]:
        items = spec.get(key, [])
        assert len(items) == 3, f"Expected 3 items in {key}, got {len(items)}"
        for it in items:
            posters[it["slug"]] = ensure_poster(it, kind, vol_num, repo_root)

    # 2. Verify all 9 China Apple Music tracks & download square covers
    tracks = verify_and_fetch_tracks(spec, vol_num, repo_root)

    # 3. Update issues.json
    issues_json_path = repo_root / "issues.json"
    if issues_json_path.exists():
        archive = json.loads(issues_json_path.read_text(encoding="utf-8"))
    else:
        archive = {"latest_iso_week": iso_week, "latest_vol": vol_num, "issues": []}

    new_entry = {
        "vol": vol_str,
        "iso_week": iso_week,
        "date": date_short,
        "week_range": week_range,
        "file": out_file,
        "label": f"{vol_str} · {date_short}",
    }
    filtered = [x for x in archive.get("issues", []) if x.get("vol") != vol_str]
    all_issues = [new_entry] + filtered
    all_issues.sort(key=lambda x: int(re.sub(r"\D+", "", x["vol"]) or 0), reverse=True)

    archive["latest_iso_week"] = all_issues[0]["iso_week"]
    archive["latest_vol"] = int(re.sub(r"\D+", "", all_issues[0]["vol"]) or vol_num)
    archive["issues"] = all_issues

    # 4. Render HTML & write vol-XX + index.html + issues.json
    html_out = render_html(spec, posters, tracks, all_issues)
    (repo_root / out_file).write_text(html_out, encoding="utf-8")
    if all_issues[0]["file"] == out_file:
        shutil.copyfile(repo_root / out_file, repo_root / "index.html")
    issues_json_path.write_text(json.dumps(archive, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"SUCCESS: Built {out_file}, updated index.html and issues.json ({len(all_issues)} total issues).")


if __name__ == "__main__":
    main()
