"""
Skill 2 — Agrégation KPI (basé sur l'API Sage 100 réelle)
Calcule le CA HT et la valeur de stock par famille d'articles, sur une période donnée.

Source des données :
- api.dotnetApi.get_catalogues()            -> libellés de famille (cL_No -> cL_Intitule)
- api.dotnetApi.get_articles()               -> stock (aR_TotalQteStock), prix (aR_PrixVen), famille (cL_No1/cL_No2)
- api.dotnetApi.get_documents_facturation()  -> factures de la période (types 6, 7)
- api.dotnetApi.get_lignes_document()        -> détail des articles vendus par facture (lP_MontantHT)

NOTE : la documentation Sage n'est pas cohérente sur la casse des champs d'un endpoint
à l'autre (ex. "numero" pour documents_facturation vs "Numero" pour documents_achat
dans les exemples de la doc). Toutes les lectures de champs passent donc par `_field()`,
qui essaie plusieurs variantes de casse plutôt que de supposer une seule orthographe exacte.
"""
import asyncio
import pandas as pd
from fastmcp import FastMCP

from api import dotnetApi

# Limite de requêtes concurrentes vers l'API Sage (évite de la saturer sur une grosse période)
_CONCURRENCY = 5


def _field(d: dict, *candidates: str, default=None):
    """
    Retourne la valeur du premier champ trouvé parmi `candidates`, en essayant
    d'abord la casse exacte puis une comparaison insensible à la casse.
    Évite les KeyError quand l'API renvoie une casse différente de la documentation.
    """
    for c in candidates:
        if c in d:
            return d[c]
    lower_map = {k.lower(): v for k, v in d.items()}
    for c in candidates:
        if c.lower() in lower_map:
            return lower_map[c.lower()]
    return default


def _famille_labels(catalogues: list[dict]) -> dict[int, str]:
    """cL_No -> cL_Intitule, pour résoudre le libellé de famille."""
    return {
        _field(c, "cL_No", "CL_No"): _field(c, "cL_Intitule", "CL_Intitule")
        for c in catalogues
    }


def _famille_id(article: dict) -> int:
    """
    Niveau de catalogue retenu comme 'famille' : cL_No2 (ex. 'Or', 'Appareils')
    si renseigné, sinon on retombe sur cL_No1 (ex. 'Bijoux', 'Accessoires').
    Adaptez ce choix de niveau à votre propre arborescence de catalogues si besoin.
    """
    return _field(article, "cL_No2", "CL_No2") or _field(article, "cL_No1", "CL_No1") or 0


async def _lignes_avec_limite(numeros_documents: list[str], sem: asyncio.Semaphore) -> list[list[dict]]:
    async def _one(num):
        async with sem:
            return await dotnetApi.get_lignes_document(num)
    return await asyncio.gather(*[_one(n) for n in numeros_documents])


async def _lignes_facturees(date_debut: str, date_fin: str) -> list[dict]:
    """
    Retourne les lignes de facture de la période, jointes au client de leur document
    (nécessaire pour toute agrégation par client, ex. get_kpi(dimension="client")
    ou get_produits_par_client). Colonnes : aR_Ref, codeClient, ca_ht, quantite.
    """
    documents = await dotnetApi.get_documents_facturation(date_debut, date_fin, types_document=[6, 7])
    if not documents:
        return []

    client_par_doc = {
        _field(d, "numero", "Numero"): _field(d, "codeClient", "CodeClient", default="Inconnu")
        for d in documents
    }
    numeros = [n for n in client_par_doc if n]

    sem = asyncio.Semaphore(_CONCURRENCY)
    lignes_par_doc = await _lignes_avec_limite(numeros, sem)

    rows = []
    for numero, lignes in zip(numeros, lignes_par_doc):
        code_client = client_par_doc.get(numero, "Inconnu")
        for ligne in lignes:
            rows.append({
                "aR_Ref": _field(ligne, "aR_Ref", "AR_Ref"),
                "codeClient": code_client,
                "ca_ht": _field(ligne, "lP_MontantHT", "LP_MontantHT", default=0),
                "quantite": _field(ligne, "lP_QteMvt", "LP_QteMvt", default=0),
            })
    return rows


def register_tools(mcp: FastMCP):

    @mcp.tool()
    async def get_kpi(dimension: str, date_debut: str, date_fin: str) -> list[dict]:
        """
        Calcule des KPIs agrégés (CA HT, % du CA) sur les factures Sage 100 de la
        période, selon la dimension choisie : "famille", "client" ou "article".
        Ajoute la valeur de stock quand dimension="famille" ou "article".
        Dates au format 'YYYY-MM-DD'. Sortie triée par CA décroissant, max 15 lignes.
        Utilisez ce tool pour toute demande de type "CA/ventes par X" où X n'est pas
        forcément une famille d'articles (ex. "CA par client").
        """
        if dimension not in {"famille", "client", "article"}:
            raise ValueError("dimension doit être 'famille', 'client' ou 'article'")

        rows = await _lignes_facturees(date_debut, date_fin)
        if not rows:
            return []
        df = pd.DataFrame(rows)

        articles = await dotnetApi.get_articles()
        article_design = {
            _field(a, "aR_Ref", "AR_Ref"): _field(a, "aR_Design", "AR_Design", default="")
            for a in articles
        }
        article_valeur_stock = {
            _field(a, "aR_Ref", "AR_Ref"): (_field(a, "aR_TotalQteStock", "AR_TotalQteStock") or 0)
            * (_field(a, "aR_PrixVen", "AR_PrixVen") or 0)
            for a in articles
        }

        stock_par_label: dict[str, float] = {}
        if dimension == "famille":
            catalogues = await dotnetApi.get_catalogues()
            labels = _famille_labels(catalogues)
            famille_par_article = {_field(a, "aR_Ref", "AR_Ref"): _famille_id(a) for a in articles}
            df["label"] = df["aR_Ref"].map(famille_par_article).map(labels).fillna("Non classé")
            for a in articles:
                fam = labels.get(_famille_id(a), "Non classé")
                ref = _field(a, "aR_Ref", "AR_Ref")
                stock_par_label[fam] = stock_par_label.get(fam, 0) + article_valeur_stock[ref]
        elif dimension == "article":
            df["label"] = df["aR_Ref"].map(article_design).replace("", pd.NA).fillna(df["aR_Ref"])
            for ref, val in article_valeur_stock.items():
                label = article_design.get(ref) or ref
                stock_par_label[label] = stock_par_label.get(label, 0) + val
        else:  # client
            df["label"] = df["codeClient"]

        ca = df.groupby("label")["ca_ht"].sum().sort_values(ascending=False)
        pct = (ca / ca.sum() * 100).round(1)

        kpi = pd.DataFrame({"label": ca.index, "ca_ht": ca.values.round(2), "pct_ca": pct.values})
        if stock_par_label:
            kpi["valeur_stock"] = [round(stock_par_label.get(l, 0), 2) for l in ca.index]

        return kpi.head(15).to_dict(orient="records")

    @mcp.tool()
    async def get_produits_par_client(date_debut: str, date_fin: str, code_client: str | None = None) -> list[dict]:
        """
        Détaille les produits achetés par client sur la période (CA HT et quantité
        par couple client/produit). Si code_client est fourni, filtre sur ce client
        uniquement. Dates au format 'YYYY-MM-DD'. Sortie triée par CA décroissant,
        limitée à 30 lignes. Utilisez ce tool pour toute demande du type
        "produits par client", "qu'achète le client X", etc.
        """
        rows = await _lignes_facturees(date_debut, date_fin)
        if not rows:
            return []
        df = pd.DataFrame(rows)

        if code_client:
            df = df[df["codeClient"] == code_client]
            if df.empty:
                return []

        articles = await dotnetApi.get_articles()
        article_design = {
            _field(a, "aR_Ref", "AR_Ref"): _field(a, "aR_Design", "AR_Design", default="")
            for a in articles
        }
        df["produit"] = df["aR_Ref"].map(article_design).replace("", pd.NA).fillna(df["aR_Ref"])

        grouped = (
            df.groupby(["codeClient", "produit"])
            .agg(ca_ht=("ca_ht", "sum"), quantite=("quantite", "sum"))
            .reset_index()
            .sort_values("ca_ht", ascending=False)
        )
        grouped["ca_ht"] = grouped["ca_ht"].round(2)
        grouped = grouped.rename(columns={"codeClient": "client"})

        return grouped.head(30).to_dict(orient="records")

    @mcp.tool()
    async def get_kpi_par_famille(date_debut: str, date_fin: str) -> list[dict]:
        """
        Calcule CA HT, % du CA et valeur de stock par famille d'articles,
        à partir des factures Sage 100 sur la période [date_debut, date_fin]
        (dates au format 'YYYY-MM-DD').
        Sortie triée par CA décroissant, limitée à 15 lignes.
        """
        catalogues, articles = await asyncio.gather(
            dotnetApi.get_catalogues(),
            dotnetApi.get_articles(),
        )
        labels = _famille_labels(catalogues)
        article_famille = {_field(a, "aR_Ref", "AR_Ref"): _famille_id(a) for a in articles}
        article_valeur_stock = {
            _field(a, "aR_Ref", "AR_Ref"): (_field(a, "aR_TotalQteStock", "AR_TotalQteStock") or 0)
            * (_field(a, "aR_PrixVen", "AR_PrixVen") or 0)
            for a in articles
        }

        documents = await dotnetApi.get_documents_facturation(date_debut, date_fin, types_document=[6, 7])
        if not documents:
            return []

        numeros = [_field(d, "numero", "Numero") for d in documents]
        numeros = [n for n in numeros if n]  # ignore les documents sans numéro exploitable

        sem = asyncio.Semaphore(_CONCURRENCY)
        lignes_par_doc = await _lignes_avec_limite(numeros, sem)

        rows = [
            {
                "aR_Ref": _field(ligne, "aR_Ref", "AR_Ref"),
                "ca_ht": _field(ligne, "lP_MontantHT", "LP_MontantHT", default=0),
            }
            for lignes in lignes_par_doc
            for ligne in lignes
        ]
        df = pd.DataFrame(rows)
        if df.empty:
            return []

        df["famille"] = df["aR_Ref"].map(article_famille).map(labels).fillna("Non classé")

        ca_famille = df.groupby("famille")["ca_ht"].sum().sort_values(ascending=False)
        pct_ca = (ca_famille / ca_famille.sum() * 100).round(1)

        stock_par_famille: dict[str, float] = {}
        for a in articles:
            ref = _field(a, "aR_Ref", "AR_Ref")
            fam = labels.get(_famille_id(a), "Non classé")
            stock_par_famille[fam] = stock_par_famille.get(fam, 0) + article_valeur_stock[ref]

        kpi = pd.DataFrame({
            "famille": ca_famille.index,
            "ca_ht": ca_famille.values,
            "pct_ca": pct_ca.values,
            "valeur_stock": [round(stock_par_famille.get(f, 0), 2) for f in ca_famille.index],
        })
        kpi["ca_ht"] = kpi["ca_ht"].round(2)

        return kpi.head(15).to_dict(orient="records")
