"""Revisa que las 100 clases existan y cumplan ~15 minutos. Uso: python tools/verificar_contenido.py"""
import json
from pathlib import Path
R = Path(__file__).resolve().parent.parent / "app" / "content"
mods = json.loads((R / "curso.json").read_text("utf-8"))["modules"]
ok = faltan = cortas = 0
for m in mods:
    fila = []
    for i in range(1, 11):
        p = R / f"m{m['n']:02d}" / f"l{i:02d}.json"
        if not p.exists(): fila.append("--"); faltan += 1; continue
        d = json.loads(p.read_text("utf-8")); w = sum(len(s["say"].split()) for s in d["steps"])
        mins = round(w / 145)
        if w < 1700 or len(d["questions"]) < 10: fila.append(f"{mins}!"); cortas += 1
        else: fila.append(f"{mins}"); ok += 1
    print(f"Módulo {m['n']:>2} {m['title'][:34]:<34} " + " ".join(f"{x:>3}" for x in fila))
print(f"\nListas: {ok}/100 | Faltan: {faltan} | Cortas o incompletas (!): {cortas}")
print("Cada número es la duración aproximada en minutos. -- = no existe todavía.")
