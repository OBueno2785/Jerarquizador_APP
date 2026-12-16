# -*- coding: utf-8 -*-
"""Motor de jerarquización de potenciales proyectos APP del Gobierno Nacional.

Implementa la metodología multicriterio de la RD 002-2026-EF/68.01:
calificación por escala interna -> normalización de rango fijo -> ponderación
-> ranking sectorial -> línea de corte en el percentil 70.
"""
import argparse
import csv
import json
import os

import metodologia as M

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SALIDAS = os.path.join(RAIZ, "salidas")

FIJOS = [1, 2, 3, 4, 5, 6, 7, 8]


def calificar(p):
    """Asigna el puntaje interno de cada indicador y el origen del dato.

    origen: 'auto'      -> derivado de fuente oficial sin supuestos adicionales
            'proxy'     -> derivado con un supuesto documentado (revisable)
            'pendiente' -> requiere información que el portafolio público no expone
    """
    c = {}

    c[1] = {"p": 1 if p["pni"] else 0, "origen": "auto",
            "nota": p["pni"] or "No identificado en el portafolio priorizado del PNI 2026-2031"}

    # La escala distingue cofinanciada total (1) de parcial (2), pero el portafolio
    # solo publica cofinanciada / autofinanciada: la parcial es un supuesto.
    if p["modalidad"] == "Autofinanciada":
        c[2] = {"p": 3, "origen": "auto", "nota": "Autofinanciada"}
    else:
        c[2] = {"p": 2, "origen": "proxy",
                "nota": "Cofinanciada, asumida parcial; bajar a 1 si no percibe tarifas ni peajes de los usuarios"}

    if p["tasa_pobreza"] is not None:
        c[3] = {"p": M.puntaje_por_rango(p["tasa_pobreza"], M.RANGOS_IND3), "origen": "proxy",
                "nota": "Tasa provincial máxima del ámbito: %.2f%% (INEI 2018)" % p["tasa_pobreza"]}
    else:
        c[3] = {"p": 1, "origen": "pendiente", "nota": "Sin provincia identificada"}

    if p["poblacion_ambito"]:
        c[4] = {"p": M.puntaje_por_rango(p["poblacion_ambito"], M.RANGOS_IND4), "origen": "proxy",
                "nota": "Población del ámbito: %s hab. (INEI 2020). Reemplazar por beneficiarios "
                        "directos del estudio" % f"{p['poblacion_ambito']:,}".replace(",", " ")}
    else:
        c[4] = {"p": 1, "origen": "pendiente", "nota": "Sin población de referencia"}

    if p["cti_uit"]:
        c[5] = {"p": M.puntaje_por_rango(p["cti_uit"], M.RANGOS_IND5), "origen": "auto",
                "nota": "CTI/CTP = %s UIT (UIT 2026 = S/ %.0f)"
                        % (f"{p['cti_uit']:,.0f}".replace(",", " "), M.UIT_2026)}
    else:
        c[5] = {"p": 1, "origen": "pendiente", "nota": "Monto de inversión no publicado"}

    # Con varias macrozonas se promedian los valores normalizados: regla propia,
    # la ficha del Anexo 2 asume una sola macrozona por proyecto.
    c[6] = {"p": None, "origen": "auto" if len(p["macrozonas"]) == 1 else "proxy", "nota": ""}

    # Cuanto mas se paga el proyecto con lo que cobra a sus usuarios, mas riesgo de demanda
    # y de financiamiento queda del lado del concesionario: las tres clases del indicador 2
    # ordenan exactamente eso, asi que el supuesto de transferencia las sigue una a una.
    NOTA7 = {1: "Cofinanciada total, sin ingresos propios: el Estado retiene demanda y financiamiento",
             2: "Cofinanciada parcial, con ingresos propios parciales: transferencia media",
             3: "Autofinanciada: demanda y financiamiento al concesionario"}
    c[7] = {"p": c[2]["p"], "origen": "proxy", "nota": NOTA7[c[2]["p"]] + " (supuesto)"}

    if p["es_oym"]:
        c[8] = {"p": 4 if p["fase"] == "Estructuración" else 1, "origen": "proxy",
                "nota": "Proyecto de O&M: escala de documentación técnica (1 o 4)"}
    else:
        c[8] = {"p": 3 if p["fase"] == "Estructuración" else 2, "origen": "proxy",
                "nota": "Supuesto por fase: Estructuración = ingeniería básica, "
                        "Formulación = ingeniería conceptual"}

    c[9] = {"p": 1, "origen": "pendiente", "nota": "Requiere brecha sectorial del PNIC 2019"}
    c[10] = {"p": 1, "origen": "pendiente", "nota": "Requiere consulta al Banco de Inversiones"}
    return c


def normalizados(p, c):
    """Valor normalizado 0-1 de cada indicador."""
    v = {}
    for i in [1, 2, 3, 4, 5, 7, 8, 9, 10]:
        lo, hi = M.INDICADORES[i]["escala"]
        v[i] = M.normalizar(c[i]["p"], lo, hi)

    contribucion = p["anexo4"]["contribucion"]
    detalle = []
    vals = []
    for mz in p["macrozonas"] or ["MLC"]:
        bruto = M.puntaje_ind6(mz, contribucion)
        lo, hi = M.RANGO_IND6[mz]
        vals.append(M.normalizar(bruto, lo, hi))
        detalle.append("%s: %d/%d-%d" % (mz, bruto, lo, hi))
    v[6] = sum(vals) / len(vals)
    c[6]["p"] = round(sum(vals) / len(vals) * 100) / 100
    c[6]["nota"] = "Anexo 4 (%s / %s) x Anexo 5 -> %s" % (
        p["anexo4"]["sector"], p["anexo4"]["subsector"], "; ".join(detalle))
    return v


def pesos_base(opcionales):
    """Pesos de los indicadores aplicados. Sin opcionales, el 15% se redistribuye
    proporcionalmente entre los ocho fijos para preservar la escala 0-1."""
    w = {i: M.INDICADORES[i]["peso"] for i in FIJOS}
    if opcionales:
        cada = M.PESO_BLOQUE_OPCIONAL / len(opcionales)
        for i in opcionales:
            w[i] = cada
    else:
        for i in FIJOS:
            w[i] = w[i] / M.PESO_BLOQUE_FIJO
    return w


def reponderar_sector(w, valores, opcionales):
    """Regla del numeral 2.2: un indicador obligatorio con el mismo valor para todos
    los proyectos del sector no se aplica y su peso se redistribuye uniformemente
    entre los demás obligatorios."""
    constantes = [i for i in FIJOS if len({round(v[i], 6) for v in valores}) == 1]
    if not constantes or len(constantes) == len(FIJOS):
        return dict(w), []
    w2 = dict(w)
    liberado = sum(w2.pop(i) for i in constantes)
    restantes = [i for i in FIJOS if i not in constantes]
    for i in restantes:
        w2[i] += liberado / len(restantes)
    for i in opcionales:
        w2.setdefault(i, w[i])
    return w2, constantes


def percentil(datos, q):
    """Percentil por interpolación lineal (equivalente a numpy.percentile)."""
    d = sorted(datos)
    if len(d) == 1:
        return d[0]
    k = (len(d) - 1) * q / 100.0
    f, cl = int(k), min(int(k) + 1, len(d) - 1)
    return d[f] + (d[cl] - d[f]) * (k - f)


def jerarquizar(proyectos, opcionales=(), campo_sector="sector"):
    w0 = pesos_base(list(opcionales))
    aplicados = FIJOS + list(opcionales)

    for p in proyectos:
        p["_calif"] = calificar(p)
        p["_norm"] = normalizados(p, p["_calif"])

    sectores = {}
    for p in proyectos:
        sectores.setdefault(p[campo_sector], []).append(p)

    resultado = []
    for sector, grupo in sorted(sectores.items()):
        evaluar(grupo, w0, opcionales, aplicados, "")
        resultado.extend(grupo)

    # Puntaje general: la reponderación se evalúa sobre todo el universo para que los
    # puntajes sean comparables entre sectores.
    puntuar(resultado, w0, opcionales, aplicados, "_gen")

    # El ranking general lo componen solo los proyectos que pasaron el corte de su sector:
    # la norma ordena y corta por sector, y el orden general sirve para asignar presupuesto
    # entre los ya seleccionados.
    for p in resultado:
        p["_rank_gen"] = None
    seleccionados = sorted((p for p in resultado if p["_seleccionado"]),
                           key=lambda x: -x["_puntaje_gen"])
    for n, p in enumerate(seleccionados, 1):
        p["_rank_gen"] = n

    resultado.sort(key=lambda x: -x["_puntaje_gen"])
    return resultado


def puntuar(grupo, w0, opcionales, aplicados, suf):
    """Aplica la reponderación y el puntaje ponderado sobre un grupo de proyectos."""
    w, constantes = reponderar_sector(w0, [p["_norm"] for p in grupo], list(opcionales))
    for p in grupo:
        p["_pesos" + suf] = w
        p["_excluidos" + suf] = constantes
        p["_puntaje" + suf] = sum(w[i] * p["_norm"][i] for i in aplicados if i in w)
    return w, constantes


def evaluar(grupo, w0, opcionales, aplicados, suf):
    """Puntaje, orden y línea de corte del percentil 70 sobre un sector."""
    w, constantes = puntuar(grupo, w0, opcionales, aplicados, suf)
    grupo.sort(key=lambda x: -x["_puntaje" + suf])
    corte = percentil([p["_puntaje" + suf] for p in grupo], M.PERCENTIL_CORTE)
    # El numeral 4 define el corte a la vez como "el percentil 70 de los puntajes" y como
    # "el 30% con los puntajes mas altos", y no fija regla de desempate. Cuando varios
    # proyectos empatan justo en la linea, el umbral deja pasar mas del 30% del sector.
    # Se marcan para poder sustentarlo: la norma llama a esto "corte inicial" y deja la
    # seleccion final a PROINVERSION segun capacidad de financiamiento y operativa.
    en_linea = sum(1 for p in grupo if abs(p["_puntaje" + suf] - corte) <= 1e-9)
    for n, p in enumerate(grupo, 1):
        p["_rank_sector"] = n
        p["_corte_sector"] = corte
        p["_seleccionado" + suf] = p["_puntaje" + suf] >= corte - 1e-9
        p["_empate_corte"] = en_linea > 1 and abs(p["_puntaje" + suf] - corte) <= 1e-9
    return w, constantes, corte


def acumular_presupuesto(res, tope):
    """Marca hasta dónde alcanza el límite de capacidad de financiamiento recorriendo
    el ranking general de mayor a menor puntaje."""
    for p in res:
        p["_acumulado"] = None
        p["_financiable"] = False
    acum = 0.0
    for p in sorted((x for x in res if x["_rank_gen"]), key=lambda x: x["_rank_gen"]):
        acum += p["monto_usd_mm"] or 0
        p["_acumulado"] = acum
        p["_financiable"] = tope is None or acum <= tope


def exportar(res, campo_sector="sector", tope=None):
    os.makedirs(SALIDAS, exist_ok=True)
    ruta = os.path.join(SALIDAS, "ranking.csv")
    # Primero el ranking general (los seleccionados de cada sector); detras, el resto
    # del portafolio ordenado por sector y puesto sectorial.
    orden = sorted(res, key=lambda x: (x["_rank_gen"] is None, x["_rank_gen"] or 0,
                                       x[campo_sector], x["_rank_sector"]))
    with open(ruta, "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.writer(fh, delimiter=";")
        wr.writerow(["Rank general", "Puntaje general",
                     "Acumulado US$ MM", "Dentro del presupuesto",
                     "Sector", "Rank sector", "Puntaje sector", "Corte P70 sector", "Sel. sector",
                     "Empate en la linea",
                     "Proyecto", "Fase", "Modalidad (portafolio)", "Ambito", "Monto US$ MM"]
                    + ["Ind %d (pt)" % i for i in range(1, 11)]
                    + ["Ind %d (norm)" % i for i in range(1, 11)])
        for p in orden:
            wr.writerow([p["_rank_gen"] or "", round(p["_puntaje_gen"], 4),
                         round(p["_acumulado"], 2) if p["_acumulado"] is not None else "",
                         ("" if not p["_rank_gen"] else
                          "sin limite" if tope is None else
                          "Si" if p["_financiable"] else "No"),
                         p[campo_sector], p["_rank_sector"], round(p["_puntaje"], 4),
                         round(p["_corte_sector"], 4), "Si" if p["_seleccionado"] else "No",
                         "Si" if p["_empate_corte"] else "No",
                         p["nombre_corto"], p["fase"], p["modalidad"], p["ambito"],
                         p["monto_usd_mm"] or ""]
                        + [p["_calif"][i]["p"] for i in range(1, 11)]
                        + [round(p["_norm"][i], 4) for i in range(1, 11)])
    return ruta


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--opcionales", default="", help="indicadores opcionales a aplicar: 9, 10 o 9,10")
    ap.add_argument("--sector", default="sector", choices=["sector", "cartera"],
                    help="nivel del ranking sectorial")
    ap.add_argument("--general", action="store_true",
                    help="imprime el ranking general en lugar de los rankings sectoriales")
    ap.add_argument("--presupuesto", type=float, default=None,
                    help="limite de capacidad de financiamiento en US$ millones")
    args = ap.parse_args()
    opcionales = [int(x) for x in args.opcionales.split(",") if x.strip()]

    proyectos = json.load(open(os.path.join(SALIDAS, "proyectos.json"), encoding="utf-8"))
    res = jerarquizar(proyectos, opcionales, args.sector)
    acumular_presupuesto(res, args.presupuesto)

    if args.general:
        gen = sorted((p for p in res if p["_rank_gen"]), key=lambda x: x["_rank_gen"])
        print("\n=== RANKING GENERAL  (%d proyectos sobre el corte de su sector, de %d "
              "| indicadores no aplicados: %s)"
              % (len(gen), len(res), res[0]["_excluidos_gen"] or "ninguno"))
        presu_marcado = False
        for p in gen:
            if args.presupuesto and not p["_financiable"] and not presu_marcado:
                print("  ---------------- limite de financiamiento US$ %.0f MM ----------------"
                      % args.presupuesto)
                presu_marcado = True
            print("  %2d. %-46s %.4f  %8s MM  acum %8.0f  %s (%d)%s" % (
                p["_rank_gen"], p["nombre_corto"][:46], p["_puntaje_gen"],
                ("US$ %.0f" % p["monto_usd_mm"]) if p["monto_usd_mm"] else "s/d",
                p["_acumulado"], p[args.sector][:22], p["_rank_sector"],
                "  = EMPATE" if p["_empate_corte"] else ""))
        ruta = exportar(res, args.sector, args.presupuesto)
        print("\nSeleccionados por el corte sectorial: %d de %d  (US$ %.0f MM)"
              % (len(gen), len(res), sum(p["monto_usd_mm"] or 0 for p in gen)))
        emp = [p for p in gen if p["_empate_corte"]]
        if emp:
            sec = sorted({p[args.sector] for p in emp})
            print("De ellos, %d entran empatados en la linea de corte de su sector (%s):"
                  " requieren sustento expreso en el informe de priorizacion." % (len(emp), ", ".join(sec)))
        if args.presupuesto:
            fin = [p for p in gen if p["_financiable"]]
            print("Dentro del limite de financiamiento: %d proyectos  (US$ %.0f MM)"
                  % (len(fin), sum(p["monto_usd_mm"] or 0 for p in fin)))
        print("CSV:", ruta)
        return

    grupos = {}
    for p in res:
        grupos.setdefault(p[args.sector], []).append(p)
    for sector, grupo in sorted(grupos.items()):
        grupo.sort(key=lambda x: x["_rank_sector"])
        aviso = "  [ATENCION: menos de 4 proyectos, ranking poco discriminante]" if len(grupo) < 4 else ""
        print("\n=== %s  (%d proyectos | corte P70 = %.4f | indicadores no aplicados: %s)%s"
              % (sector, len(grupo), grupo[0]["_corte_sector"],
                 grupo[0]["_excluidos"] or "ninguno", aviso))
        for p in grupo:
            print("  %s %2d. %-52s %.4f  %s%s" % (
                ">>" if p["_seleccionado"] else "  ", p["_rank_sector"], p["nombre_corto"][:52],
                p["_puntaje"], p["fase"][:5], "  = EMPATE EN LA LINEA" if p["_empate_corte"] else ""))
        emp = [p for p in grupo if p["_empate_corte"]]
        nsel = sum(1 for p in grupo if p["_seleccionado"])
        if emp:
            print("  [EMPATE] %d proyectos comparten el puntaje de corte: el sector selecciona %d de %d"
                  " (%.0f%%), sobre el 30%% que cita el numeral 4." % (len(emp), nsel, len(grupo),
                                                                      100.0 * nsel / len(grupo)))
            print("           La norma no fija desempate y llama a esto 'corte inicial': la seleccion"
                  " final entre ellos la define PROINVERSION por capacidad de financiamiento y operativa.")

    ruta = exportar(res, args.sector, args.presupuesto)
    sel = [p for p in res if p["_seleccionado"]]
    print("\nSeleccionados sobre la linea de corte: %d de %d  (US$ %.0f MM)"
          % (len(sel), len(res), sum(p["monto_usd_mm"] or 0 for p in sel)))
    emp = [p for p in sel if p["_empate_corte"]]
    if emp:
        sec = sorted({p[args.sector] for p in emp})
        print("De ellos, %d entran empatados en la linea de corte de su sector (%s):"
              " requieren sustento expreso en el informe de priorizacion." % (len(emp), ", ".join(sec)))
    print("CSV:", ruta)


if __name__ == "__main__":
    main()
