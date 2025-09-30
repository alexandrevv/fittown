
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enriquecedor de músicas com BPM e adequação p/ academia (GetSongBPM + Spotify opcional) - v2.0

Mudança chave:
- NÃO usa mais /v1/audio-features do Spotify (muitos apps novos estão recebendo 403).
- Usa GetSongBPM API para obter BPM.
- Spotify continua opcional APENAS para buscar gêneros do(s) artista(s) e links; se der 403/401, seguimos sem gêneros.

Como usar:
1) Crie uma conta no GetSongBPM e obtenha a chave: https://getsongbpm.com/api
   Exporte no terminal:
       export GETSONGBPM_KEY="sua_chave"
2) (Opcional) Para gêneros/links via Spotify:
       export SPOTIFY_CLIENT_ID="seu_client_id"
       export SPOTIFY_CLIENT_SECRET="seu_client_secret"
3) Rode:
       python enriquecer_bpm_gsbpm.py --input musicas_identificadas.csv --output musicas_com_bpm.csv
"""

import os
import time
import argparse
import logging
import requests
import pandas as pd
from rapidfuzz import fuzz

# ------------------------------- Configuração ---------------------------------

BANNED_ARTISTS = {"anitta"}

ELECTRONIC_KEYWORDS = {
    "electronic", "dance", "edm", "house", "techno", "trance", "dubstep",
    "drum and bass", "dnb", "electro", "big room", "hardstyle", "progressive house",
    "bass house", "tech house", "deep house", "future house"
}

MIN_BPM = 100
MIN_DANCEABILITY = 0.55
MIN_ENERGY = 0.60
SPOTIFY_MARKET = "BR"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("bpm-enricher-gsbpm")

# --------------------------- GetSongBPM (BPM) ---------------------------------

def gsbpm_search_bpm(api_key, artist, title):
    """
    Busca BPM no GetSongBPM.
    Docs: https://getsongbpm.com/api
    Endpoints típicos:
      /search/?api_key=KEY&artist=ARTIST&song=TITLE
    Retorno esperado: JSON com lista de 'search' contendo 'tempo' (BPM).
    """
    if not api_key:
        return None
    params = {
        "api_key": api_key,
        "artist": artist or "",
        "song": title or ""
    }
    url = "https://api.getsongbpm.com/search/"
    try:
        r = requests.get(url, params=params, timeout=30)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "2"))
            logger.warning(f"GetSongBPM rate limit. Aguardando {wait}s...")
            time.sleep(wait)
            r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json() if r.content else {}
        # Alguns formatos retornam: {'search': [{'tempo': 128, 'song_title': 'x', 'artist': {...}}]}
        items = data.get("search") or data.get("result") or []
        if not isinstance(items, list) or not items:
            return None

        # Scoring simples por similaridade "Artist - Title"
        target = f"{(artist or '').lower()} - {(title or '').lower()}".strip(" -")
        best_item, best_score = None, -1
        for it in items:
            it_title = str(it.get("song_title") or it.get("title") or "")
            it_artist = ""
            aobj = it.get("artist") or it.get("artists")
            if isinstance(aobj, dict):
                it_artist = aobj.get("name") or aobj.get("artist_name") or ""
            elif isinstance(aobj, list) and aobj:
                it_artist = aobj[0].get("name") or aobj[0].get("artist_name") or ""
            cand = f"{it_artist.lower()} - {it_title.lower()}"
            score = fuzz.token_set_ratio(target, cand)
            if score > best_score:
                best_score, best_item = score, it
        if not best_item:
            return None

        tempo = best_item.get("tempo")
        # às vezes é string; converter
        try:
            tempo = float(tempo) if tempo is not None else None
        except:
            tempo = None
        return tempo
    except requests.HTTPError as e:
        logger.error(f"GetSongBPM HTTPError: {e}")
        return None
    except Exception as e:
        logger.warning(f"GetSongBPM erro inesperado: {e}")
        return None

# ------------------- Spotify (OPCIONAL para gêneros/links) --------------------

def get_spotify_token():
    cid = os.getenv("SPOTIFY_CLIENT_ID")
    csec = os.getenv("SPOTIFY_CLIENT_SECRET")
    if not cid or not csec:
        return None
    try:
        resp = requests.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "client_credentials"},
            auth=(cid, csec),
            timeout=30
        )
        if resp.status_code != 200:
            logger.warning(f"Falha para obter token Spotify: {resp.status_code} {resp.text}")
            return None
        return resp.json()["access_token"]
    except Exception as e:
        logger.warning(f"Erro ao obter token Spotify: {e}")
        return None

class SpotifyOpt:
    def __init__(self):
        self.token = get_spotify_token()
        if self.token:
            logger.info("Spotify opcional habilitado (para gêneros/links).")
        else:
            logger.info("Spotify opcional DESABILITADO (sem credenciais).")

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, url, params=None, retry=True):
        if not self.token:
            raise RuntimeError("Spotify desabilitado")
        resp = requests.get(url, headers=self._headers(), params=params or {}, timeout=30)
        if resp.status_code == 429 and retry:
            wait = int(resp.headers.get("Retry-After", "2"))
            logger.warning(f"Spotify rate limit. Aguardando {wait}s...")
            time.sleep(wait)
            return self.get(url, params, retry=False)
        if resp.status_code in (401, 403) and retry:
            logger.warning(f"Spotify 401/403. Renovando token...")
            self.token = get_spotify_token()
            if not self.token:
                raise RuntimeError("Token Spotify indisponível após renovação")
            return self.get(url, params, retry=False)
        resp.raise_for_status()
        return resp.json()

    def search_track(self, artist, title, market=SPOTIFY_MARKET):
        if not self.token:
            return None
        parts = []
        if title: parts.append(f'track:"{title}"')
        if artist: parts.append(f'artist:"{artist}"')
        if not parts: return None
        q = " ".join(parts)
        data = self.get("https://api.spotify.com/v1/search",
                        params={"q": q, "type": "track", "limit": 10, "market": market})
        items = data.get("tracks", {}).get("items", [])
        if not items:
            q2 = f"{artist} {title}".strip()
            if not q2:
                return None
            data = self.get("https://api.spotify.com/v1/search",
                            params={"q": q2, "type": "track", "limit": 10, "market": market})
            items = data.get("tracks", {}).get("items", [])
            if not items:
                return None
        target = f"{(artist or '').lower()} - {(title or '').lower()}".strip(" -")
        best, best_score = None, -1
        for it in items:
            cand_artist = ", ".join([a["name"] for a in it["artists"]])
            cand_title = it["name"]
            cand_str = f"{cand_artist.lower()} - {cand_title.lower()}"
            score = fuzz.token_set_ratio(target, cand_str)
            if score > best_score:
                best, best_score = it, score
        return {
            "track_id": best["id"],
            "track_name": best["name"],
            "artists": [a["name"] for a in best["artists"]],
            "artist_ids": [a["id"] for a in best["artists"]],
            "album_name": best["album"]["name"],
            "popularity": best.get("popularity", None),
            "preview_url": best.get("preview_url", None),
            "external_url": best["external_urls"]["spotify"]
        }

    def get_artist_genres(self, artist_id):
        if not self.token:
            return []
        data = self.get(f"https://api.spotify.com/v1/artists/{artist_id}")
        return data.get("genres", [])

# -------------------------- Regras de Adequação -------------------------------

def is_banned_artist(artists):
    for a in artists:
        if a.lower() in BANNED_ARTISTS:
            return True
    return False

def is_electronic_genre(genre_list):
    if not genre_list:
        return False
    genres_lower = [g.lower() for g in genre_list]
    for g in genres_lower:
        for kw in ELECTRONIC_KEYWORDS:
            if kw in g:
                return True
    return False

def is_gym_suitable(artists, bpm, danceability=None, energy=None, genres=None):
    if is_banned_artist(artists):
        return False
    if bpm is None or bpm < MIN_BPM:
        return False
    if is_electronic_genre(genres):
        return True
    # danceability/energy só estão disponíveis se um dia migrarmos para outra fonte; mantidos por compatibilidade
    if (danceability is not None and danceability >= MIN_DANCEABILITY) or \
       (energy is not None and energy >= MIN_ENERGY):
        return True
    return False

# --------------------------------- Pipeline -----------------------------------

def enrich_csv(input_csv, output_csv):
    df = pd.read_csv(input_csv)
    if not {"artist", "title"}.issubset(df.columns):
        raise ValueError("O CSV de entrada precisa ter as colunas 'artist' e 'title'.")

    gsbpm_key = os.getenv("GETSONGBPM_KEY")
    sp = SpotifyOpt()  # pode ficar sem token; tudo opcional

    # Colunas de saída
    df["bpm"] = pd.NA
    df["spotify_url"] = ""
    df["spotify_track_name"] = ""
    df["spotify_artists"] = ""
    df["spotify_album"] = ""
    df["artist_genres"] = ""
    df["adequada_para_academia"] = False

    for idx, row in df.iterrows():
        artist = str(row.get("artist") or "").strip()
        title = str(row.get("title") or "").strip()
        if not artist and not title:
            logger.info(f"[{idx}] Linha sem dados de artista e título. Pulando.")
            continue

        # 1) BPM via GetSongBPM
        bpm = gsbpm_search_bpm(gsbpm_key, artist, title)
        if isinstance(bpm, (int, float)):
            df.at[idx, "bpm"] = round(float(bpm), 2)

        # 2) (Opcional) gêneros/links via Spotify
        genres = set()
        if sp.token:
            try:
                found = sp.search_track(artist, title)
                if found:
                    df.at[idx, "spotify_url"] = found["external_url"]
                    df.at[idx, "spotify_track_name"] = found["track_name"]
                    df.at[idx, "spotify_artists"] = ", ".join(found["artists"])
                    df.at[idx, "spotify_album"] = found["album_name"]
                    for aid in found["artist_ids"]:
                        try:
                            g = sp.get_artist_genres(aid) or []
                            genres.update(g)
                            time.sleep(0.05)
                        except Exception as e:
                            logger.warning(f"[{idx}] Falha ao obter gêneros do artista {aid}: {e}")
            except Exception as e:
                logger.warning(f"[{idx}] Spotify opcional falhou: {e}")

        df.at[idx, "artist_genres"] = "|".join(sorted(genres))

        # 3) Adequação
        artists_list = [a.strip() for a in (df.at[idx, "spotify_artists"] or artist).split(",") if a.strip()]
        suitable = is_gym_suitable(
            artists=artists_list,
            bpm=float(df.at[idx, "bpm"]) if pd.notna(df.at[idx, "bpm"]) else None,
            genres=list(genres)
        )
        df.at[idx, "adequada_para_academia"] = bool(suitable)

        logger.info(f"[{idx}] OK: {artist} - {title} | BPM={df.at[idx,'bpm']} | genres={len(genres)} | adequada={suitable}")
        time.sleep(0.05)

    df.to_csv(output_csv, index=False, encoding="utf-8")
    logger.info(f"Arquivo salvo em: {output_csv}")

def main():
    parser = argparse.ArgumentParser(description="Enriquecer CSV de músicas com BPM via GetSongBPM e (opcional) gêneros/links Spotify.")
    parser.add_argument("--input", "-i", required=True, help="Caminho do CSV de entrada (colunas: artist,title).")
    parser.add_argument("--output", "-o", default="musicas_com_bpm.csv", help="Caminho do CSV de saída.")
    args = parser.parse_args()
    enrich_csv(args.input, args.output)

if __name__ == "__main__":
    main()
