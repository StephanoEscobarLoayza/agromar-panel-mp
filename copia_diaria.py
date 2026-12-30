"""Copia diaria de los datos: una vez al día el panel guarda todas las tablas en `respaldos/diarios/datos-AAAA-MM-DD.json.gz`
y conserva las 30 más recientes. Solo lee de la base. La carpeta `respaldos/` no se sube a git.

Como la copia se toma a primera hora del día (o apenas se enciende el panel), guarda cómo quedó todo lo anotado hasta el día anterior.
"""
import gzip
import json
import os
from pathlib import Path
from typing import Optional

from sqlalchemy import text

from reporte_base import ahora_peru

CARPETA = Path(__file__).resolve().parent / "respaldos" / "diarios"
CONSERVAR = 30


def hacer_copia(engine, carpeta: Path = CARPETA, dia=None) -> Optional[Path]:
    """Guarda la copia del día si todavía no existe y borra las que pasen de CONSERVAR. Devuelve el archivo nuevo, o None."""
    dia = dia or ahora_peru().date()
    destino = carpeta / f"datos-{dia:%Y-%m-%d}.json.gz"
    if destino.exists():                      # ya se hizo hoy: ni siquiera se consulta la base
        return None
    with engine.begin() as conn:              # una sola transacción, para que todas las tablas sean del mismo momento
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        nombres = [r.tablename for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"))]
        tablas = {t: [dict(r._mapping) for r in conn.execute(text(f'SELECT * FROM public."{t}"'))] for t in nombres}
    carpeta.mkdir(parents=True, exist_ok=True)
    provisional = carpeta / (destino.name + ".tmp")       # si se apaga la PC a medias, no queda una copia incompleta con el nombre bueno
    with gzip.open(provisional, "wt", encoding="utf-8") as f:
        json.dump({"tomada": ahora_peru().isoformat(), "tablas": tablas}, f, ensure_ascii=False, default=str)
    os.replace(provisional, destino)
    for vieja in sorted(carpeta.glob("datos-*.json.gz"))[:-CONSERVAR]:
        vieja.unlink()
    return destino
