"""Srovnání HD se všemi obcemi s 1 000–1 999 obyvateli (Monitor státní pokladny MF).

Použití:
    /usr/bin/python3 -I tools/vsechny_obce/extract.py <dl_dir> <data_dir>

<dl_dir> musí obsahovat (stáhnout ručně, soubory jsou velké a do repa nepatří):
  2023_12_Data_CSUIS_FINM.zip, 2024_12_Data_CSUIS_FINM.zip, 2025_12_Data_CSUIS_FINM.zip
      https://monitor.statnipokladna.gov.cz/data/extrakty/csv/FinM/{rok}_12_Data_CSUIS_FINM.zip
  2025_12_Data_CSUIS_ROZV.zip
      https://monitor.statnipokladna.gov.cz/data/extrakty/csv/Rozvaha/2025_12_Data_CSUIS_ROZV.zip
  CIS_UCJED.CSV (číselník účetních jednotek: IČO, kód obce, počet obyvatel k 1. 1.)
      https://monitor.statnipokladna.gov.cz/data/csv/CIS_UCJED.CSV

Výstup do <data_dir>:
  obce_1000-1999_ukazatele_2025.csv  jeden řádek = jedna obec, ukazatele v Kč na obyvatele
  obce_1000-1999_srovnani_2025.csv   jeden řádek = jeden ukazatel: hodnota HD, kvartily, medián, pořadí
"""
import csv
import os
import statistics
import sys
import zipfile
from collections import defaultdict

HD_ICO = '00536008'
ROK = 2025
IO_ROKY = (2023, 2024, 2025)
POP_MIN, POP_MAX = 1000, 1999

# Ukazatele: klíč, název, skupina, popis výpočtu. Pořadí = pořadí na stránce.
UKAZATELE = [
    ('dane', 'Daňové příjmy', 'celkem', 'třída 1 bez položky 1122 (daň placená obcí sama sobě), rok 2025'),
    ('vydaje', 'Výdaje celkem', 'celkem', 'třídy 5 a 6 bez § 6330 a bez protějšku položky 1122, rok 2025'),
    ('io', 'Investice a opravy', 'celkem', 'třída 6 + položka 5171, průměr let 2023–2025'),
    ('penize', 'Peníze na účtech', 'celkem', 'účty 231, 244 a 245 k 31. 12. 2025, děleno obyvateli k 1. 1. 2026'),
    ('urad', 'Obecní úřad (po odečtení příspěvku státu a poplatků)', 'agenda',
     '§ 6171 provozní výdaje minus příspěvek na výkon státní správy (4112) a správní poplatky (1361)'),
    ('zastupitelstvo', 'Zastupitelstvo (odměny a jeho provoz)', 'agenda', '§ 6112 provozní výdaje'),
    ('skolstvi', 'Školství (bez dotací jen přeposlaných škole)', 'agenda', '§ 3111–3299 provozní výdaje bez položky 5336'),
    ('odpady', 'Odpady: náklady obce', 'agenda', '§ 3721–3729 provozní výdaje'),
    ('odpady_doplatek', 'Odpady: doplatek obce', 'agenda',
     '§ 3721–3729 provozní výdaje minus poplatek za odpady (1337, 1340, 1345) a příjmy v § 3721–3729 (např. odměna EKO-KOM)'),
    ('silnice', 'Silnice a chodníky', 'agenda', '§ 2212 a 2219 provozní výdaje'),
    ('osvetleni', 'Veřejné osvětlení', 'agenda', '§ 3631 provozní výdaje'),
    ('zelen', 'Veřejná zeleň', 'agenda', '§ 3745 provozní výdaje'),
    ('kultura', 'Kultura a akce obce', 'agenda', '§ 3311–3399 provozní výdaje'),
    ('sport', 'Sport a zájmová činnost', 'agenda', '§ 3411–3429 provozní výdaje'),
    ('hasici', 'Hasiči', 'agenda', '§ 5512 provozní výdaje'),
    ('socialni', 'Sociální služby a pomoc', 'agenda', '§ 4311–4399 provozní výdaje'),
    ('hrbitov', 'Hřbitov', 'agenda', '§ 3632 provozní výdaje'),
    ('budovy', 'Byty a nebytové prostory', 'agenda', '§ 3612 a 3613 provozní výdaje'),
]
AGENDY = {  # klíč -> funkce paragraf -> bool
    'zastupitelstvo': lambda p: p == 6112,
    'skolstvi': lambda p: 3111 <= p <= 3299,
    'odpady': lambda p: 3721 <= p <= 3729,
    'silnice': lambda p: p in (2212, 2219),
    'osvetleni': lambda p: p == 3631,
    'zelen': lambda p: p == 3745,
    'kultura': lambda p: 3311 <= p <= 3399,
    'sport': lambda p: 3411 <= p <= 3429,
    'hasici': lambda p: p == 5512,
    'socialni': lambda p: 4311 <= p <= 4399,
    'hrbitov': lambda p: p == 3632,
    'budovy': lambda p: p in (3612, 3613),
}


def num(s):
    s = s.strip()
    if not s:
        return 0.0
    neg = s.endswith('-')
    v = float(s.rstrip('-'))
    return -v if neg else v


def load_obce(path):
    """IČO -> {kod, nazev, nuts, pop{rok: obyvatel k 1. 1.}} pro obce a města (druh 04, bez Prahy)."""
    obce = {}
    with open(path, encoding='utf-8', errors='replace') as f:
        r = csv.reader(f, delimiter=';')
        next(r)
        for x in r:
            if x[16] != '04' or x[17] == '11' or not x[30]:
                continue
            ico = x[3]
            o = obce.setdefault(ico, {'kod': x[30], 'nazev': x[34], 'nuts': x[11], 'pop': {}})
            year = int(x[2][:4])
            if x[2][4:] == '0101' and x[19].strip('0'):
                o['pop'][year] = int(x[19])
            if x[1] == '99991231':  # current record: current name and okres
                o.update(kod=x[30], nazev=x[34], nuts=x[11])
    return obce


def load_finm(zpath, icos):
    """IČO -> list of (paragraf, položka, skutečnost) z FINM201."""
    rows = defaultdict(list)
    with zipfile.ZipFile(zpath) as z:
        name = next(n for n in z.namelist() if os.path.basename(n).upper().startswith('FINM201'))
        with z.open(name) as f:
            f.readline()
            for raw in f:
                p = raw.split(b';')
                if len(p) < 13:
                    continue
                ico = p[4].decode('ascii', 'replace').strip()
                if ico in icos:
                    rows[ico].append((int(p[8]), p[9].decode('ascii').strip(), num(p[12].decode('ascii'))))
    return rows


def load_rozv(zpath, icos):
    """IČO -> {syntetický účet: netto běžné období}."""
    t = defaultdict(lambda: defaultdict(float))
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            with z.open(name) as f:
                f.readline()
                for raw in f:
                    p = raw.split(b';')
                    if len(p) < 13:
                        continue
                    ico = p[4].decode('ascii', 'replace').strip()
                    syn = p[9].decode('ascii', 'replace').strip()
                    if ico in icos and syn in ('231', '244', '245', '281', '451'):
                        t[ico][syn] += num(p[12].decode('ascii'))
    return t


def fin_totals(rows):
    """Ukazatele jedné obce a roku v Kč (ne na obyvatele)."""
    d = defaultdict(float)
    for par, pol, sk in rows:
        c = pol[0]
        if pol == '1122':
            d['dppo_obec'] += sk
        elif c == '1':
            d['dane'] += sk
        if pol in ('1337', '1340', '1345'):
            d['odpady_poplatek'] += sk
        if pol == '4112':
            d['prispevek_statu'] += sk
        if pol == '1361':
            d['spravni_poplatky'] += sk
        if c in '1234' and 3721 <= par <= 3729:
            d['odpady_prijmy'] += sk
        if c in '56' and par not in (0, 6330):
            d['vydaje'] += sk
            if c == '6' or pol == '5171':
                d['io'] += sk
        if c == '5' and pol != '5336':  # provozní výdaje bez dotací jen přeposlaných vlastní organizaci
            if par == 6171:
                d['urad_hruby'] += sk
            for k, test in AGENDY.items():
                if test(par):
                    d[k] += sk
    d['vydaje'] -= d['dppo_obec']
    d['urad'] = d['urad_hruby'] - d['prispevek_statu'] - d['spravni_poplatky']
    d['odpady_doplatek'] = d['odpady'] - d['odpady_poplatek'] - d['odpady_prijmy']
    return d


def quantile(xs, q):
    """Lineární interpolace (stejně jako Excel QUARTIL.INC)."""
    xs = sorted(xs)
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def main():
    dl, out = sys.argv[1], sys.argv[2]
    obce = load_obce(os.path.join(dl, 'CIS_UCJED.CSV'))

    def avg_pop(o, y):  # přibližně stav k 1. 7. roku y: průměr stavů k 1. 1. y a 1. 1. y+1
        a, b = o['pop'].get(y), o['pop'].get(y + 1)
        return (a + b) / 2 if a and b else None

    group = {ico: o for ico, o in obce.items()
             if avg_pop(o, ROK) and POP_MIN <= avg_pop(o, ROK) <= POP_MAX}
    assert HD_ICO in group, 'HD není ve skupině'
    print('obcí ve skupině:', len(group), file=sys.stderr)

    fin = {y: load_finm(os.path.join(dl, f'{y}_12_Data_CSUIS_FINM.zip'), group) for y in IO_ROKY}
    rozv = load_rozv(os.path.join(dl, f'{ROK}_12_Data_CSUIS_ROZV.zip'), group)

    rows = []
    for ico, o in sorted(group.items(), key=lambda kv: kv[1]['nazev']):
        if ico not in fin[ROK]:
            print('chybí FIN 2025:', o['nazev'], file=sys.stderr)
            continue
        pop = avg_pop(o, ROK)
        d = fin_totals(fin[ROK][ico])
        r = {'ico': ico, 'kod_obce': o['kod'], 'obec': o['nazev'].replace('Obec ', '').replace('Město ', '').replace('Městys ', ''),
             'nuts_okres': o['nuts'], 'obyv_1_1_2025': o['pop'].get(ROK), 'obyv_1_1_2026': o['pop'].get(ROK + 1),
             'obyv_prumer_2025': round(pop, 1)}
        for k, _, _, _ in UKAZATELE:
            if k == 'io':
                vals = [fin_totals(fin[y][ico])['io'] / avg_pop(o, y) for y in IO_ROKY if ico in fin[y] and avg_pop(o, y)]
                r[k] = round(sum(vals) / len(vals), 1) if len(vals) == len(IO_ROKY) else ''
            elif k == 'penize':
                t = rozv.get(ico)
                r[k] = round((t['231'] + t['244'] + t['245']) / o['pop'][ROK + 1], 1) if t else ''
            else:
                r[k] = round(d[k] / pop, 1)
        t = rozv.get(ico)
        r['uvery_kc'] = round(t['281'] + t['451'], 2) if t else ''
        # hrubé částky pro kontrolu a pro odpady
        for k in ('urad_hruby', 'prispevek_statu', 'spravni_poplatky', 'odpady', 'odpady_poplatek', 'odpady_prijmy'):
            r[k + '_kc'] = round(d[k], 2)
        rows.append(r)

    cols = list(rows[0].keys())
    with open(os.path.join(out, 'obce_1000-1999_ukazatele_2025.csv'), 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    hd = next(r for r in rows if r['ico'] == HD_ICO)
    summ = []
    for k, nazev, skupina, popis in UKAZATELE:
        vals = [r[k] for r in rows if r[k] != '']
        if skupina == 'agenda':
            gross = 'urad_hruby_kc' if k == 'urad' else ('odpady_kc' if k == 'odpady_doplatek' else None)
            if gross:
                base = [r for r in rows if r[k] != '' and r[gross] > 0]
            else:
                base = [r for r in rows if r[k] != '' and r[k] > 0]
            vals = [r[k] for r in base]
        hv = hd[k]
        summ.append({
            'ukazatel': k, 'nazev': nazev, 'skupina': skupina, 'vypocet': popis,
            'hd_kc_na_obyv': hv, 'obci_ve_srovnani': len(vals), 'obci_ve_skupine': len(rows),
            'p25': round(quantile(vals, .25), 1), 'median': round(quantile(vals, .5), 1), 'p75': round(quantile(vals, .75), 1),
            'podil_obci_s_nizsi_hodnotou_pct': round(100 * sum(v < hv for v in vals) / len(vals), 1),
        })
    with open(os.path.join(out, 'obce_1000-1999_srovnani_2025.csv'), 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(summ[0].keys()))
        w.writeheader()
        w.writerows(summ)
    for s in summ:
        print(f"{s['nazev'][:45]:45} HD {s['hd_kc_na_obyv']:>9} | {s['p25']:>8} {s['median']:>8} {s['p75']:>8} | n={s['obci_ve_srovnani']:>4} | níž {s['podil_obci_s_nizsi_hodnotou_pct']:>5} %",
              file=sys.stderr)
    print('HD:', {k: hd[k] for k in cols if k.endswith('_kc') or k.startswith('obyv')}, file=sys.stderr)
    print('obcí s úvěrem:', sum(1 for r in rows if r['uvery_kc'] not in ('', 0, 0.0) and r['uvery_kc'] > 0), 'z', len(rows), file=sys.stderr)


if __name__ == '__main__':
    main()
