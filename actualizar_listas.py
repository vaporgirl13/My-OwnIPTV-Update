#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Actualiza los enlaces de los canales de tus listas que vienen de iptv-org.

Que hace:
  * Lee mapa_global.csv: dice, para cada canal de cada lista, cual es su
    identificador (tvg-id) en iptv-org.
  * Descarga el index.m3u actual de iptv-org y busca cada canal POR ESE
    IDENTIFICADOR (no por el nombre, que cambia).
  * Si el canal esta: pone el enlace actual (y sus cabeceras) en tu lista.
    Tu nombre, tu tvg-id de guia, tu logo y tu grupo no se tocan.
  * Si el canal NO esta: conserva el ultimo enlace que tenia y lo anota en
    el informe. Si algun dia vuelve a aparecer, se actualiza solo, porque
    cada ejecucion vuelve a intentar todos los canales del mapa.
  * Los canales que no estan en el mapa (los que no vienen de iptv-org) no
    se tocan.
  * PAUSAR CANALES (tu decides): escribe el nombre de un canal en pausar.txt
    y se quita de la lista principal, pero su ultimo enlace, su categoria y
    su fecha quedan guardados en canales_en_pausa.json. Cuando el index
    publique para ese canal un enlace distinto al que tenia, vuelve solo a su
    categoria. Para traerlo de vuelta ya (con su ultimo enlace), escribe su
    nombre en reanudar.txt (vuelve con su ultimo enlace, y como cualquier
    canal toma luego el enlace del index, salvo que ese enlace lo hayas
    descartado). Solo se pueden pausar canales que estan en
    mapa_global.csv, porque si no el actualizador no sabria cuando volver.
  * CANALES CAIDOS (tu decides): escribe el nombre de un canal que no te
    carga en no_funcionan.txt (una linea por canal). En la siguiente
    ejecucion se descarta su enlace actual y se pone la siguiente
    alternativa publicada en iptv-org. El enlace descartado se guarda en
    enlaces_descartados.csv y nunca se vuelve a poner, aunque el index lo
    siga publicando. El nombre se borra de no_funcionan.txt al cambiarlo; si
    el nuevo tampoco carga, vuelve a escribir el nombre y pasa al siguiente.
  * Opcional: con la API de iptv-org (streams.json / channels.json) anota en
    el informe los enlaces alternativos COMPLETOS (con User-Agent y Referer si
    los tienen) y los canales reemplazados. Nunca los usa
    automaticamente: solo sugiere.

Solo usa la biblioteca estandar de Python 3.
"""
import argparse
import csv
import json
import os
import re
import sys
import datetime
import urllib.request
from urllib.parse import urlparse

INDEX_URL = "https://iptv-org.github.io/iptv/index.m3u"
STREAMS_URL = "https://iptv-org.github.io/api/streams.json"
CHANNELS_URL = "https://iptv-org.github.io/api/channels.json"

MIN_INDEX = 5000          # un index con menos canales se considera descarga rota
MAX_MISSING = 0.5         # si falta mas de esta fraccion del mapa, algo va mal
HDR_ATTRS = ("http-user-agent", "http-referrer")
MAX_ALTS = 10             # alternativas completas que se listan por canal en el informe
FLAGGED_FILE = "no_funcionan.txt"
DISCARDED_FILE = "enlaces_descartados.csv"
PAUSE_FILE = "pausar.txt"
RESUME_FILE = "reanudar.txt"
PAUSED_STATE = "canales_en_pausa.json"


# ----------------------------------------------------------------- utilidades
def fetch(src):
    """Lee un archivo local o descarga una URL. Devuelve texto."""
    if os.path.exists(src):
        with open(src, "rb") as fh:
            data = fh.read()
    else:
        req = urllib.request.Request(src, headers={"User-Agent": "listas-iptv-actualizador/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = resp.read()
    return data.decode("utf-8", "replace")


def parse_m3u(text):
    """Devuelve (cabecera, entradas). Cada entrada: extinf, extra[], url."""
    header = ""
    entries = []
    cur = None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#EXTM3U"):
            if not header:
                header = line.rstrip()
            continue
        if s.startswith("#EXTINF"):
            cur = {"extinf": line.rstrip(), "extra": [], "url": None}
            continue
        if s.startswith("#"):
            if cur is not None:
                cur["extra"].append(line.rstrip())
            continue
        if cur is not None:
            cur["url"] = s
            entries.append(cur)
            cur = None
    return header, entries


def attr(extinf, name):
    m = re.search(r'(?:^|\s)' + re.escape(name) + r'="([^"]*)"', extinf)
    return m.group(1) if m else ""


def chan_name(extinf):
    return extinf.rsplit(",", 1)[-1].strip()


def sync_headers(extinf, new_extinf):
    """Copia http-user-agent / http-referrer del canal nuevo al tuyo."""
    for a in HDR_ATTRS:
        extinf = re.sub(r'\s+' + re.escape(a) + r'="[^"]*"', "", extinf)
        v = attr(new_extinf, a)
        if v:
            if " group-title=" in extinf:
                extinf = extinf.replace(" group-title=", ' %s="%s" group-title=' % (a, v), 1)
            else:
                extinf = extinf.replace("#EXTINF:-1", '#EXTINF:-1 %s="%s"' % (a, v), 1)
    return extinf


def host(u):
    try:
        return urlparse(u).netloc or u[:40]
    except Exception:
        return u[:40]


def norm(name):
    """Compara nombres sin importar mayusculas ni espacios repetidos."""
    return " ".join(name.split()).casefold()


def read_flagged(path):
    """Lee no_funcionan.txt. Devuelve (lineas, {nombre_normalizado: nombre})."""
    if not os.path.exists(path):
        return [], {}
    with open(path, encoding="utf-8-sig") as fh:
        lines = fh.read().splitlines()
    names = {}
    for l in lines:
        s = l.strip()
        if s and not s.startswith("#"):
            names[norm(s)] = s
    return lines, names


def read_discarded(path):
    d = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                d.setdefault((r["archivo"], r["canal"]), set()).add(r["url"])
    return d


def discarded_text(d):
    rows = ["archivo,canal,url"]
    for (a, c), urls in sorted(d.items()):
        for u in sorted(urls):
            rows.append(",".join('"%s"' % x.replace('"', '""') for x in (a, c, u)))
    return "\n".join(rows) + "\n"


def candidates(tid, new, alts, evitar, actual):
    """Enlaces posibles para un canal, en orden: el del index, los del mismo
    feed y luego los de otros feeds. Se saltan los descartados."""
    chan, _, feed = tid.partition("@")
    out, seen = [], set()

    def add(url, extra, extinf, ua, ref, feed_, calidad, del_index):
        if not url or url in seen or url in evitar or url == actual:
            return
        seen.add(url)
        if extra is None:
            extra = []
            if ua:
                extra.append("#EXTVLCOPT:http-user-agent=" + ua)
            if ref:
                extra.append("#EXTVLCOPT:http-referrer=" + ref)
        out.append({"url": url, "extra": extra, "extinf": extinf, "feed": feed_ or "-",
                    "quality": calidad or "-", "index": del_index})

    if new:
        add(new["url"], list(new["extra"]), new["extinf"], None, None, feed, "", True)
    lst = alts.get(chan, [])
    for x in lst:
        if (x.get("feed") or "") == feed:
            add(x["url"], None, "#EXTINF:-1", x.get("user_agent"), x.get("referrer") or x.get("http_referrer"),
                x.get("feed"), x.get("quality"), False)
    for x in lst:
        add(x["url"], None, "#EXTINF:-1", x.get("user_agent"), x.get("referrer") or x.get("http_referrer"),
            x.get("feed"), x.get("quality"), False)
    return out


def read_paused(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def rewrite_flagged(path, lines, done):
    """Quita de un archivo de nombres las lineas ya procesadas (deja comentarios)."""
    resto = [l for l in lines if not (l.strip() and not l.strip().startswith("#") and norm(l) in done)]
    write_atomic(path, "\n".join(resto) + "\n")


def insert_entry(entries, ent):
    """Pone la entrada al final de su categoria (o al final de la lista)."""
    g = attr(ent["extinf"], "group-title")
    pos = None
    for i, e in enumerate(entries):
        if g and attr(e["extinf"], "group-title") == g:
            pos = i
    if pos is None:
        entries.append(ent)
    else:
        entries.insert(pos + 1, ent)


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def load_json(src, label, warns):
    try:
        return json.loads(fetch(src))
    except Exception as e:  # la API es opcional
        warns.append("No se pudo leer %s (%s). Se sigue sin ella." % (label, type(e).__name__))
        return None


# ------------------------------------------------------------------ principal
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mapa", default="mapa_global.csv")
    ap.add_argument("--index", default=INDEX_URL, help="URL o archivo local del index.m3u")
    ap.add_argument("--streams", default=STREAMS_URL, help="URL o archivo de streams.json ('' = no usar)")
    ap.add_argument("--channels", default=CHANNELS_URL, help="URL o archivo de channels.json ('' = no usar)")
    ap.add_argument("--carpeta", default=".", help="carpeta donde estan tus listas")
    ap.add_argument("--informe", default="informe_actualizacion.md")
    ap.add_argument("--no-funcionan", default=FLAGGED_FILE, help="archivo con los canales que no cargan")
    ap.add_argument("--descartados", default=DISCARDED_FILE, help="archivo donde se guardan los enlaces descartados")
    ap.add_argument("--pausar", default=PAUSE_FILE, help="archivo con los canales a quitar de la lista")
    ap.add_argument("--reanudar", default=RESUME_FILE, help="archivo con los canales a devolver ya a la lista")
    ap.add_argument("--en-pausa", default=PAUSED_STATE, help="archivo donde se guardan los canales en pausa")
    ap.add_argument("--dry-run", action="store_true", help="no escribe nada")
    args = ap.parse_args()

    warns = []

    # 1) index actual de iptv-org
    try:
        _, idx_entries = parse_m3u(fetch(args.index))
    except Exception as e:
        print("ERROR: no se pudo descargar el index de iptv-org (%s). No se cambia nada." % type(e).__name__)
        return 2
    index = {}
    for e in idx_entries:
        tid = attr(e["extinf"], "tvg-id")
        if tid and tid not in index:
            index[tid] = e
    if len(index) < MIN_INDEX:
        print("ERROR: el index solo trae %d canales (se esperaban mas de %d). Descarga rota; no se cambia nada."
              % (len(index), MIN_INDEX))
        return 2

    # 2) mapa: (archivo, nombre en tu lista) -> tvg-id en iptv-org
    mapa = {}
    with open(args.mapa, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            mapa[(row["archivo"], row["nombre_en_tu_lista"])] = row["tvg_id_iptv_org"]
    if not mapa:
        print("ERROR: el mapa esta vacio.")
        return 2

    # 3) API opcional (solo para sugerencias)
    streams = load_json(args.streams, "streams.json", warns) if args.streams else None
    channels = load_json(args.channels, "channels.json", warns) if args.channels else None
    alts = {}
    if isinstance(streams, list):
        for s in streams:
            if isinstance(s, dict) and s.get("channel") and s.get("url"):
                alts.setdefault(s["channel"], []).append(s)
    repl = {}
    if isinstance(channels, list):
        for c in channels:
            if isinstance(c, dict) and c.get("replaced_by"):
                repl[c.get("id")] = c["replaced_by"]

    # 3b) canales marcados como caidos y enlaces ya descartados
    flag_path = os.path.join(args.carpeta, args.no_funcionan)
    disc_path = os.path.join(args.carpeta, args.descartados)
    flag_lines, flag_names = read_flagged(flag_path)
    disc = read_discarded(disc_path)
    asignados = {}
    procesados = set()
    swapped, sin_alt, retenidos = [], [], []
    en_mapa = set(norm(n) for (_, n) in mapa)
    for k, v in sorted(flag_names.items()):
        if k not in en_mapa:
            warns.append("\"%s\" esta en %s pero no aparece en mapa_global.csv (no viene de iptv-org o el nombre "
                         "no coincide con el de tu lista); no se cambia." % (v, args.no_funcionan))

    # 3c) canales a pausar / reanudar y estado de los que ya estan en pausa
    pause_path = os.path.join(args.carpeta, args.pausar)
    resume_path = os.path.join(args.carpeta, args.reanudar)
    state_path = os.path.join(args.carpeta, args.en_pausa)
    pause_lines, pause_names = read_flagged(pause_path)
    resume_lines, resume_names = read_flagged(resume_path)
    en_pausa = read_paused(state_path)
    hoy = datetime.date.today().isoformat()
    puestos, vueltos = [], []
    pausa_hecha, reanuda_hecha = set(), set()
    estado_cambio = False
    for k, v in sorted(list(pause_names.items()) + list(resume_names.items())):
        if k not in en_mapa and k in pause_names:
            warns.append("\"%s\" esta en %s pero no aparece en mapa_global.csv; no se pausa (no podria volver solo)."
                         % (v, args.pausar))

    # 4) procesar cada lista
    updated, missing, ok = [], [], 0
    outputs = {}
    archivos = sorted(set(a for a, _ in mapa))
    for arch in archivos:
        path = os.path.join(args.carpeta, arch)
        if not os.path.exists(path):
            warns.append("No encuentro %s en el repositorio; se omite." % arch)
            continue
        text = open(path, encoding="utf-8").read()
        header, entries = parse_m3u(text)
        changed = False
        vistos = set()
        # --- pausar: se quitan de la lista y se guardan
        conservar = []
        for e in entries:
            nm = chan_name(e["extinf"])
            tid = mapa.get((arch, nm))
            if tid is not None and norm(nm) in pause_names:
                nidx = index.get(tid)
                en_pausa.append({"archivo": arch, "canal": nm, "tvg_id": tid, "extinf": e["extinf"],
                                 "extra": list(e["extra"]), "url": e["url"], "url_index": nidx["url"] if nidx else None,
                                 "pausado": hoy})
                puestos.append({"archivo": arch, "canal": nm, "url": e["url"]})
                pausa_hecha.add(norm(nm))
                vistos.add(nm)
                changed = True
                estado_cambio = True
                continue
            conservar.append(e)
        entries = conservar
        # --- reanudar: vuelven por orden tuya o porque el index publico un enlace distinto
        for p in [x for x in en_pausa if x["archivo"] == arch and norm(x["canal"]) not in pausa_hecha]:
            key = (arch, p["canal"])
            nidx = index.get(p["tvg_id"])
            manual = norm(p["canal"]) in resume_names
            nuevo = None
            if manual:
                nuevo = {"extinf": p["extinf"], "extra": list(p["extra"]), "url": p["url"], "motivo": "orden tuya (reanudar.txt)"}
            elif nidx is not None and nidx["url"] not in (p["url"], p.get("url_index")) \
                    and nidx["url"] not in disc.get(key, ()):
                nuevo = {"extinf": sync_headers(p["extinf"], nidx["extinf"]), "extra": list(nidx["extra"]),
                         "url": nidx["url"], "motivo": "el index publico un enlace distinto"}
            if nuevo:
                ent = {"extinf": nuevo["extinf"], "extra": nuevo["extra"], "url": nuevo["url"]}
                insert_entry(entries, ent)
                en_pausa.remove(p)
                vueltos.append({"archivo": arch, "canal": p["canal"], "ent": ent, "motivo": nuevo["motivo"]})
                if manual:
                    reanuda_hecha.add(norm(p["canal"]))
                changed = True
                estado_cambio = True
        for p in en_pausa:
            if p["archivo"] == arch:
                vistos.add(p["canal"])
        for e in entries:
            nm = chan_name(e["extinf"])
            tid = mapa.get((arch, nm))
            if tid is None:
                continue
            vistos.add(nm)
            new = index.get(tid)
            key = (arch, nm)
            if norm(nm) in flag_names:
                evitar = set(disc.get(key, ())) | asignados.get(key, set())
                cands = candidates(tid, new, alts, evitar | set([e["url"]]), e["url"])
                if not cands:
                    sin_alt.append({"archivo": arch, "canal": nm, "url": e["url"]})
                    continue
                c = cands[0]
                disc.setdefault(key, set()).add(e["url"])
                asignados.setdefault(key, set()).add(c["url"])
                swapped.append({"archivo": arch, "canal": nm, "antes": e["url"], "ahora": c["url"],
                                "feed": c["feed"], "quality": c["quality"], "quedan": len(cands) - 1,
                                "index": c["index"]})
                e["url"] = c["url"]
                e["extra"] = list(c["extra"])
                e["extinf"] = sync_headers(e["extinf"], c["extinf"])
                changed = True
                procesados.add(norm(nm))
                continue
            if new is not None and new["url"] in disc.get(key, ()):
                retenidos.append({"archivo": arch, "canal": nm, "url": new["url"]})
                continue
            if new is None:
                chan = tid.split("@")[0]
                info = {"archivo": arch, "canal": nm, "id": tid,
                        "alt": [{"feed": x.get("feed") or "-", "quality": x.get("quality") or "-", "url": x["url"],
                                 "ua": x.get("user_agent") or "", "ref": x.get("referrer") or x.get("http_referrer") or ""}
                                for x in alts.get(chan, [])[:MAX_ALTS]],
                        "repl": repl.get(chan)}
                missing.append(info)
                continue
            if new["url"] == e["url"] and new["extra"] == e["extra"]:
                ok += 1
                continue
            updated.append({"archivo": arch, "canal": nm, "antes": host(e["url"]), "ahora": host(new["url"])})
            e["url"] = new["url"]
            e["extra"] = list(new["extra"])
            e["extinf"] = sync_headers(e["extinf"], new["extinf"])
            changed = True
        perdidos = sorted(n for (a, n) in mapa if a == arch and n not in vistos)
        if perdidos:
            warns.append("%s: el mapa menciona %d canal(es) que ya no estan con ese nombre en la lista (%s%s). "
                         "Si les cambiaste el nombre, actualiza mapa_global.csv."
                         % (arch, len(perdidos), "; ".join(perdidos[:5]), "..." if len(perdidos) > 5 else ""))
        if changed:
            out = [header or "#EXTM3U"]
            for e in entries:
                out.append(e["extinf"])
                out.extend(e["extra"])
                out.append(e["url"])
            outputs[path] = "\n".join(out) + "\n"

    total = ok + len(updated) + len(missing) + len(swapped) + len(retenidos) + len(sin_alt)
    if total and len(missing) / float(total) > MAX_MISSING:
        print("ERROR: faltan %d de %d canales en iptv-org. Parece un fallo; no se cambia nada." % (len(missing), total))
        return 2

    # 5) informe (sin fecha, para no crear cambios vacios cada dia)
    L = ["# Informe de actualizacion de listas", "",
         "- Canales revisados: %d" % total,
         "- Sin cambios: %d" % ok,
         "- Enlaces actualizados: %d" % len(updated),
         "- Cambiados por estar marcados como caidos: %d" % len(swapped),
         "- No estan hoy en iptv-org (se conserva el enlace anterior): %d" % len(missing), ""]
    if updated:
        L += ["## Enlaces actualizados", "", "| Lista | Canal | Antes | Ahora |", "|---|---|---|---|"]
        for u in updated:
            L.append("| %s | %s | %s | %s |" % (u["archivo"], u["canal"], u["antes"], u["ahora"]))
        L.append("")
    if puestos:
        L += ["## Canales puestos en pausa", "",
              "Se quitaron de la lista. Vuelven solos cuando el index publique un enlace distinto.", ""]
        for u in puestos:
            L.append("- **%s** (%s) - ultimo enlace: `%s`" % (u["canal"], u["archivo"], u["url"]))
        L.append("")
    if vueltos:
        L += ["## Canales que volvieron a la lista", ""]
        for u in vueltos:
            L.append("- **%s** (%s) - %s: `%s`" % (u["canal"], u["archivo"], u["motivo"], u["ent"]["url"]))
        L.append("")
    if en_pausa:
        L += ["## Canales en pausa", "",
              "Esperando un enlace nuevo en el index (o que los reanudes con %s)." % args.reanudar, ""]
        for p in sorted(en_pausa, key=lambda x: (x["archivo"], x["canal"].lower())):
            L.append("- **%s** (%s) - en pausa desde %s - ultimo enlace: `%s`" % (p["canal"], p["archivo"], p["pausado"], p["url"]))
        L.append("")
    if swapped:
        L += ["## Cambiados por estar marcados como caidos", "",
              "Se descarto el enlace anterior y se puso el siguiente publicado. Si tampoco carga, "
              "vuelve a escribir el nombre en %s." % args.no_funcionan, ""]
        for u in swapped:
            L.append("- **%s** (%s)" % (u["canal"], u["archivo"]))
            L.append("  - descartado: `%s`" % u["antes"])
            L.append("  - nuevo: `%s` (%s, feed %s, calidad %s)" % (
                u["ahora"], "del index" if u["index"] else "alternativa publicada", u["feed"], u["quality"]))
            L.append("  - alternativas que quedan sin probar: %d" % u["quedan"])
        L.append("")
    if sin_alt:
        L += ["## Marcados como caidos pero sin otro enlace", "",
              "No hay mas enlaces publicados. Se conserva el actual y el nombre sigue en %s; "
              "se vuelve a intentar en cada ejecucion." % args.no_funcionan, ""]
        for u in sin_alt:
            L.append("- **%s** (%s) - `%s`" % (u["canal"], u["archivo"], u["url"]))
        L.append("")
    if retenidos:
        L += ["## Enlaces descartados que el index sigue publicando", "",
              "Se conserva el enlace que tienes. Cuando el index publique otro distinto, se actualizara solo.", ""]
        for u in retenidos:
            L.append("- **%s** (%s) - `%s`" % (u["canal"], u["archivo"], u["url"]))
        L.append("")
    if missing:
        L += ["## No estan hoy en iptv-org", "",
              "Se conserva el ultimo enlace. Si vuelven a aparecer, se actualizaran solos.", ""]
        for m in missing:
            line = "- **%s** (%s) - `%s`" % (m["canal"], m["archivo"], m["id"])
            if m["repl"]:
                line += " - iptv-org dice que fue reemplazado por `%s`" % m["repl"]
            L.append(line)
            for a in m["alt"]:
                L.append("  - alternativa publicada: feed %s, calidad %s" % (a["feed"], a["quality"]))
                L.append("    - enlace: `%s`" % a["url"])
                if a["ua"]:
                    L.append("    - User-Agent: `%s`" % a["ua"])
                if a["ref"]:
                    L.append("    - Referer: `%s`" % a["ref"])
        L.append("")
    if warns:
        L += ["## Avisos", ""] + ["- " + w for w in warns] + [""]
    report = "\n".join(L)

    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not args.dry_run:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")

    if args.dry_run:
        print("(dry-run: no se escribio nada)")
        return 0
    for path, text in outputs.items():
        write_atomic(path, text)
    if swapped:
        write_atomic(disc_path, discarded_text(disc))
    if (procesados | pausa_hecha) and os.path.exists(flag_path):
        rewrite_flagged(flag_path, flag_lines, procesados | pausa_hecha)
    if pausa_hecha:
        rewrite_flagged(pause_path, pause_lines, pausa_hecha)
    if reanuda_hecha:
        rewrite_flagged(resume_path, resume_lines, reanuda_hecha)
    if estado_cambio:
        write_atomic(state_path, json.dumps(en_pausa, ensure_ascii=False, indent=2) + "\n")
    write_atomic(os.path.join(args.carpeta, args.informe), report + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
