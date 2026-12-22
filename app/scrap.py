"""Independent scrap ledger. Existing KP1/X6S/P21 tables are never changed."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import Column, Date, DateTime, Integer, BigInteger, String, UniqueConstraint, select, delete
from sqlalchemy.orm import Session
from .database import Base, get_db

CATALOGO = {
    'proyecto': ['KP1', 'P21', 'X6S'],
    'causa': ['MANO DE OBRA', 'MÉTODO', 'MÁQUINA', 'MATERIAL', 'MEDIO AMBIENTE'],
    'motivo': ['Error operativo', 'Costura Fragilizada', 'Modificación de Diseño', 'Defecto de Quilting', 'Defecto de Máquina', 'Retrabajo de fundas terminadas', 'Costura de Chute', 'Pieza contorno menor', 'Diametro Apoyacabeza', 'Daño por cuchilla', 'Slits no conforme', 'Borde Irregular', 'Corte realizado con estencil errado', 'Pieza obsoleta por cambio de ingeniería', 'Recupero de material para Costura', 'Corte con sacabocado errado', 'Setup de máquina y validaciones', 'Panel KP1', 'Corte con materia prima equivocada', 'Recupero de Pieza', 'Pruebas y testeos'],
    'sector': ['Corte', 'Costura', 'Calidad', 'Proceso', 'Recupero de Pieza', 'Mantenimiento', 'Logística'],
}

class ScrapValor(Base):
    __tablename__ = 'scrap_valores'
    id = Column(Integer, primary_key=True)
    dia = Column(Date, nullable=False, index=True)
    categoria = Column(String(24), nullable=False)
    concepto = Column(String(140), nullable=False)
    centavos = Column(BigInteger, nullable=False, default=0)
    actualizado_en = Column(DateTime(timezone=True), nullable=False)
    __table_args__ = (UniqueConstraint('dia', 'categoria', 'concepto', name='uq_scrap_dia_categoria_concepto'),)

class ScrapMeta(Base):
    __tablename__ = 'scrap_metas'
    id = Column(Integer, primary_key=True)
    mes = Column(Date, nullable=False, unique=True)
    centavos = Column(BigInteger, nullable=False, default=0)

class ScrapMetaDiaria(Base):
    __tablename__ = 'scrap_metas_diarias'
    id = Column(Integer, primary_key=True)
    mes = Column(Date, nullable=False, unique=True)
    centavos = Column(BigInteger, nullable=False, default=0)

class Entrada(BaseModel):
    dia: date
    valores: dict[str, dict[str, str]]

class MetaEntrada(BaseModel):
    mes: date
    monto: str

publico = APIRouter()
api = APIRouter(prefix='/api/scrap', tags=['scrap'])

def centavos(valor):
    try:
        d = Decimal(str(valor))
        if not d.is_finite() or d < 0 or d > Decimal('90000000000000000.00'):
            raise ValueError()
        return int((d * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, 'Ingresá montos válidos, no negativos, con punto decimal.')

def vacio():
    return {cat: {nombre: 0 for nombre in nombres} for cat, nombres in CATALOGO.items()}

def datos_dia(db, dia):
    valores = vacio()
    for r in db.scalars(select(ScrapValor).where(ScrapValor.dia == dia)):
        if r.categoria in valores and r.concepto in valores[r.categoria]:
            valores[r.categoria][r.concepto] = r.centavos
    return valores

def resumen(db, dia):
    inicio = dia.replace(day=1)
    siguiente = (inicio.replace(day=28) + timedelta(days=4)).replace(day=1)
    filas = db.scalars(select(ScrapValor).where(ScrapValor.dia >= inicio, ScrapValor.dia < siguiente)).all()
    por_dia = defaultdict(vacio)
    for fila in filas:
        if fila.categoria in CATALOGO and fila.concepto in CATALOGO[fila.categoria]:
            por_dia[fila.dia][fila.categoria][fila.concepto] = fila.centavos
    mes = vacio()
    for datos in por_dia.values():
        for cat, items in datos.items():
            for k, v in items.items():
                mes[cat][k] += v
    diario = []
    acumulado = 0
    for n in range(1, (siguiente-inicio).days+1):
        fecha = inicio.replace(day=n)
        acumulado += sum(por_dia[fecha]['proyecto'].values())
        diario.append({'dia': n, 'total': sum(por_dia[fecha]['proyecto'].values()), 'acumulado': acumulado})
    meta = db.scalar(select(ScrapMeta).where(ScrapMeta.mes == inicio))
    meta_diaria = db.scalar(select(ScrapMetaDiaria).where(ScrapMetaDiaria.mes == inicio))
    return {'dia': dia.isoformat(), 'valores': datos_dia(db, dia), 'mes': mes, 'serie': diario,
            'meta_mes': meta.centavos if meta else 0, 'meta_dia': meta_diaria.centavos if meta_diaria else 0, 'catalogo': CATALOGO}

@publico.get('/scrap')
def pagina():
    return FileResponse(Path(__file__).parent / 'static' / 'scrap.html')

@api.get('')
def consultar(dia: date | None = None, db: Session = Depends(get_db)):
    return resumen(db, dia or datetime.now(ZoneInfo('America/Argentina/Buenos_Aires')).date())

@api.put('')
def guardar(entrada: Entrada, db: Session = Depends(get_db)):
    if set(entrada.valores) != set(CATALOGO) or any(set(entrada.valores[cat]) != set(items) for cat, items in CATALOGO.items()):
        raise HTTPException(422, 'Faltan conceptos o hay conceptos no reconocidos.')
    import datetime as dt
    ahora = dt.datetime.now(dt.timezone.utc)
    nuevos = {(cat, item): centavos(valor) for cat, datos in entrada.valores.items() for item, valor in datos.items()}
    existentes = {(r.categoria, r.concepto): r for r in db.scalars(select(ScrapValor).where(ScrapValor.dia == entrada.dia))}
    for (cat, item), valor in nuevos.items():
        fila = existentes.get((cat, item))
        if fila:
            fila.centavos = valor
            fila.actualizado_en = ahora
        else:
            db.add(ScrapValor(dia=entrada.dia, categoria=cat, concepto=item, centavos=valor, actualizado_en=ahora))
    db.commit()
    return resumen(db, entrada.dia)

@api.put('/meta')
def guardar_meta(entrada: MetaEntrada, db: Session = Depends(get_db)):
    if entrada.mes.day != 1:
        raise HTTPException(422, 'El mes debe comenzar el día 1.')
    valor = centavos(entrada.monto)
    fila = db.scalar(select(ScrapMeta).where(ScrapMeta.mes == entrada.mes))
    if fila:
        fila.centavos = valor
    else:
        db.add(ScrapMeta(mes=entrada.mes, centavos=valor))
    db.commit()
    return {'meta_mes': valor}


@api.put('/meta-diaria')
def guardar_meta_diaria(entrada: MetaEntrada, db: Session = Depends(get_db)):
    if entrada.mes.day != 1:
        raise HTTPException(422, 'El mes debe comenzar el día 1.')
    valor = centavos(entrada.monto)
    fila = db.scalar(select(ScrapMetaDiaria).where(ScrapMetaDiaria.mes == entrada.mes))
    if fila:
        fila.centavos = valor
    else:
        db.add(ScrapMetaDiaria(mes=entrada.mes, centavos=valor))
    db.commit()
    return {'meta_dia': valor}

@publico.get('/scrap/registros')
def pagina_registros():
    return FileResponse(Path(__file__).parent / 'static' / 'scrap_registros.html')

@api.get('/registros')
def listar_registros(db: Session = Depends(get_db)):
    """One summary per recorded day, with all nonzero concepts and four totals."""
    filas = db.scalars(select(ScrapValor).order_by(ScrapValor.dia.desc(), ScrapValor.categoria, ScrapValor.concepto)).all()
    agrupados = {}
    for fila in filas:
        clave = fila.dia.isoformat()
        grupo = agrupados.setdefault(clave, {
            'dia': clave,
            'totales': {categoria: 0 for categoria in CATALOGO},
            'detalle': {categoria: [] for categoria in CATALOGO},
            'actualizado_en': None,
        })
        if fila.categoria not in CATALOGO:
            continue
        grupo['totales'][fila.categoria] += fila.centavos
        grupo['detalle'][fila.categoria].append({'concepto': fila.concepto, 'centavos': fila.centavos})
        if grupo['actualizado_en'] is None or fila.actualizado_en.isoformat() > grupo['actualizado_en']:
            grupo['actualizado_en'] = fila.actualizado_en.isoformat()
    return {'registros': list(agrupados.values())}

@api.delete('/registros/{dia}')
def borrar_dia(dia: date, db: Session = Depends(get_db)):
    """Delete only scrap classifications for the specified day; leave targets and other projects intact."""
    resultado = db.execute(delete(ScrapValor).where(ScrapValor.dia == dia))
    db.commit()
    if not resultado.rowcount:
        raise HTTPException(404, 'No hay registros de scrap para esa fecha.')
    return {'dia': dia.isoformat(), 'eliminados': resultado.rowcount}
