from datetime import date, datetime, timedelta
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import DateTime, ForeignKey, Integer, String, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, mapped_column, Session
from .database import Base, get_db
from .models import Isla, ahora

BASE_DIR = Path(__file__).parent

class KP1EstadoFundas(Base):
    __tablename__ = "kp1_estado_fundas"
    id: Mapped[int] = mapped_column(primary_key=True)
    isla_id: Mapped[int] = mapped_column(ForeignKey("islas.id"), nullable=False)
    liberadas_hoy: Mapped[int] = mapped_column(Integer, nullable=False)
    terminadas_dia_anterior: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pendientes_inspeccion: Mapped[int] = mapped_column(Integer, nullable=False)
    en_retrabajo: Mapped[int] = mapped_column(Integer, nullable=False)
    comentario: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime, default=ahora, nullable=False, index=True)

class KP1Objetivo(Base):
    __tablename__ = "kp1_objetivos"
    isla_id: Mapped[int] = mapped_column(ForeignKey("islas.id"), primary_key=True)
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)

class EstadoIn(BaseModel):
    isla_id: int
    liberadas_hoy: int
    pendientes_inspeccion: int
    en_retrabajo: int
    comentario: str | None = None

class ObjetivoIn(BaseModel):
    cantidad: int

def requiere_login(request: Request):
    if not request.session.get("auth"):
        raise HTTPException(401, "No autenticado")

publico = APIRouter()
api = APIRouter(prefix="/kp1/api", dependencies=[Depends(requiere_login)])

@publico.get("/kp1/estado")
def pagina_estado(request: Request):
    if not request.session.get("auth"):
        return RedirectResponse("/login")
    return FileResponse(BASE_DIR / "static" / "estado_kp1.html")

@api.post("/estado-fundas", status_code=201)
def guardar_estado(datos: EstadoIn, db: Session = Depends(get_db)):
    isla=db.get(Isla, datos.isla_id)
    if not isla or not isla.activa:
        raise HTTPException(400, "Isla inválida")
    cantidades=(datos.liberadas_hoy, datos.pendientes_inspeccion, datos.en_retrabajo)
    if any(v<0 or v>2147483647 for v in cantidades):
        raise HTTPException(400, "Ingresá cantidades enteras no negativas")
    comentario=(datos.comentario or "").strip()
    if len(comentario)>1000:
        raise HTTPException(400, "Comentario demasiado largo")
    # Último registro de inspección de esta isla en una fecha anterior.
    inicio_hoy = datetime.combine(ahora().date(), datetime.min.time())
    anterior = db.scalars(select(KP1EstadoFundas).where(
        KP1EstadoFundas.isla_id == datos.isla_id,
        KP1EstadoFundas.creado_en < inicio_hoy
    ).order_by(KP1EstadoFundas.creado_en.desc(), KP1EstadoFundas.id.desc()).limit(1)).first()
    pendientes_previos = max(0, anterior.pendientes_inspeccion) if anterior else 0
    anteriores_liberadas = min(datos.liberadas_hoy, pendientes_previos)
    r=KP1EstadoFundas(isla_id=datos.isla_id,liberadas_hoy=datos.liberadas_hoy, terminadas_dia_anterior=anteriores_liberadas,
        pendientes_inspeccion=datos.pendientes_inspeccion,en_retrabajo=datos.en_retrabajo,
        comentario=comentario or None)
    db.add(r);db.commit();db.refresh(r)
    return {"id":r.id,"creado_en":r.creado_en.isoformat()}

@api.get("/estado-fundas")
def listar_estados(desde: date | None=None,hasta: date | None=None,db: Session=Depends(get_db)):
    if desde and hasta and desde>hasta:
        raise HTTPException(400,"Rango de fechas inválido")
    q=select(KP1EstadoFundas)
    if desde: q=q.where(KP1EstadoFundas.creado_en>=datetime.combine(desde,datetime.min.time()))
    if hasta: q=q.where(KP1EstadoFundas.creado_en<datetime.combine(hasta+timedelta(days=1),datetime.min.time()))
    registros=db.scalars(q.order_by(KP1EstadoFundas.creado_en.desc(),KP1EstadoFundas.id.desc()).limit(1000)).all()
    islas={i.id:i.nombre for i in db.scalars(select(Isla))}
    return [{"id":r.id,"isla_id":r.isla_id,"isla":islas.get(r.isla_id,"Sin isla"),
        "creado_en":r.creado_en.isoformat(),"comentario":r.comentario or "",
        "liberadas_hoy":r.liberadas_hoy, "terminadas_dia_anterior": r.terminadas_dia_anterior,"pendientes_inspeccion":r.pendientes_inspeccion,
        "en_retrabajo":r.en_retrabajo} for r in registros]

@api.delete("/estado-fundas/{registro_id}")
def borrar_estado(registro_id:int,db:Session=Depends(get_db)):
    r=db.get(KP1EstadoFundas,registro_id)
    if not r: raise HTTPException(404,"Registro no encontrado")
    db.delete(r);db.commit()
    return {"borrado":registro_id}

@api.get("/objetivos")
def listar_objetivos(db:Session=Depends(get_db)):
    islas=db.scalars(select(Isla).where(Isla.activa).order_by(Isla.id)).all()
    objetivos={o.isla_id:o.cantidad for o in db.scalars(select(KP1Objetivo))}
    return [{"isla_id":i.id,"isla":i.nombre,"cantidad":objetivos.get(i.id)} for i in islas]

@api.put("/objetivos/{isla_id}")
def guardar_objetivo(isla_id:int,datos:ObjetivoIn,db:Session=Depends(get_db)):
    isla=db.get(Isla,isla_id)
    if not isla or not isla.activa: raise HTTPException(404,"Isla no encontrada")
    if not 1<=datos.cantidad<=2147483647: raise HTTPException(400,"Objetivo inválido")
    t=KP1Objetivo.__table__
    q=pg_insert(t).values(isla_id=isla_id,cantidad=datos.cantidad)
    db.execute(q.on_conflict_do_update(index_elements=[t.c.isla_id],set_={"cantidad":datos.cantidad}))
    db.commit()
    return {"isla_id":isla_id,"cantidad":datos.cantidad}
