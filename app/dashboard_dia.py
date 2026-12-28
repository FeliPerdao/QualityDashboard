from datetime import date, datetime, timedelta
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select, func, Table, Column, Integer, MetaData
from sqlalchemy.orm import Session
from .database import get_db
from .models import Isla, Registro, Defecto, registro_defectos, ahora
from . import x6s, p21, kp1_estado

BASE_DIR = Path(__file__).parent
# Read existing objective tables without requiring removed ORM classes.
_obj_meta = MetaData()
_x6s_obj = Table("x6s_objetivos", _obj_meta, Column("isla_id", Integer, primary_key=True), Column("cantidad", Integer))
_p21_obj = Table("p21_objetivos", _obj_meta, Column("isla_id", Integer, primary_key=True), Column("cantidad", Integer))
publico = APIRouter()
api = APIRouter(prefix="/api/dashboard-dia")

def login(request: Request):
    if not request.session.get("auth"):
        raise HTTPException(401, "No autenticado")

@publico.get("/dashboard-dia")
def pagina(request: Request):
    if not request.session.get("auth"):
        return RedirectResponse("/login")
    return FileResponse(BASE_DIR / "static" / "dashboard_dia.html")

@api.get("")
def datos(request: Request, fecha: date | None = None, db: Session = Depends(get_db)):
    login(request)
    fecha = fecha or ahora().date()
    inicio = datetime.combine(fecha, datetime.min.time())
    fin = inicio + timedelta(days=1)
    islas = db.scalars(select(Isla).where(Isla.activa).order_by(Isla.id)).all()
    configuraciones = [
        ("KP1", kp1_estado.KP1EstadoFundas, kp1_estado.KP1Objetivo, Registro, Defecto, registro_defectos),
        ("X6S", x6s.X6SEstadoFundas, _x6s_obj, x6s.X6SRegistro, x6s.X6SDefecto, x6s.x6s_registro_defectos),
        ("P21", p21.P21EstadoFundas, _p21_obj, p21.P21Registro, p21.P21Defecto, p21.p21_registro_defectos),
    ]
    proyectos = []
    for nombre, Estado, Objetivo, RegistroModelo, DefectoModelo, enlace in configuraciones:
        if isinstance(Objetivo, Table):
            objetivos = {int(i): int(c) for i, c in db.execute(select(Objetivo.c.isla_id, Objetivo.c.cantidad)).all()}
        else:
            objetivos = {o.isla_id: o.cantidad for o in db.scalars(select(Objetivo))}
        ultimos = {}
        estados = db.scalars(
            select(Estado).where(Estado.creado_en >= inicio, Estado.creado_en < fin)
            .order_by(Estado.creado_en.desc(), Estado.id.desc())
        ).all()
        for estado in estados:
            ultimos.setdefault(estado.isla_id, estado)
        # Una funda puede tener varios modos de falla; se cuenta cada asociacion registrada.
        defectos = db.execute(
            select(RegistroModelo.isla_id, DefectoModelo.nombre, func.count(enlace.c.registro_id))
            .select_from(enlace)
            .join(RegistroModelo, RegistroModelo.id == enlace.c.registro_id)
            .join(DefectoModelo, DefectoModelo.id == enlace.c.defecto_id)
            .where(RegistroModelo.creado_en >= inicio, RegistroModelo.creado_en < fin)
            .group_by(RegistroModelo.isla_id, DefectoModelo.nombre)
        ).all()
        por_isla = {i.id: {} for i in islas}
        for isla_id, modo, cantidad in defectos:
            por_isla.setdefault(isla_id, {})[modo] = int(cantidad)
        filas = []
        for isla in islas:
            estado = ultimos.get(isla.id)
            objetivo = objetivos.get(isla.id)
            liberadas = max(0, estado.liberadas_hoy - estado.terminadas_dia_anterior) if estado else None
            porcentaje = round(estado.liberadas_hoy * 100 / objetivo, 2) if estado and objetivo else None
            filas.append({
                "isla_id": isla.id, "isla": isla.nombre,
                "liberadas": liberadas, "terminadas_dia_anterior": estado.terminadas_dia_anterior if estado else 0, "pendientes_inspeccion": estado.pendientes_inspeccion if estado else None,
                "en_retrabajo": estado.en_retrabajo if estado else None,
                "objetivo": objetivo, "porcentaje": porcentaje,
                "fecha_estado": estado.creado_en.isoformat() if estado else None,
                "defectos": por_isla.get(isla.id, {}),
            })
        filas.sort(key=lambda r: (r["porcentaje"] is None, -(r["porcentaje"] or 0), r["isla"]))
        proyectos.append({"proyecto": nombre, "islas": filas})
    return {"fecha": fecha.isoformat(), "proyectos": proyectos}
