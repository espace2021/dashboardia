"""
Couche API — Client HTTP vers Sage 100 Commerciale (InfoSoft)
Toutes les fonctions retournent directement le champ `value` de la réponse
(ou lèvent une exception si isSuccess=false), conformément à l'enveloppe
{isSuccess, value, error} utilisée par tous les services API-Sage.

Variables d'environnement attendues (.env, déjà présentes dans le projet) :
- DOTNET_API_BASE  → ex. https://isdevsvr.ddns.net/SageCommerciale/api/v1
- API_TOKEN        → token Bearer fourni par InfoSoft
"""
import os
import httpx
from dotenv import load_dotenv
load_dotenv()
BASE_URL = os.getenv("DOTNET_API_BASE", "").rstrip("/")
API_TOKEN = os.getenv("API_TOKEN", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}


async def api_get(path: str, params: dict | None = None):
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30, verify=False) as client:
        resp = await client.get(path, headers=_headers(), params=params)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("isSuccess", False):
            raise RuntimeError(f"Sage API error on GET {path}: {data.get('error')}")
        return data["value"]


async def api_post(path: str, payload: dict):
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30, verify=False) as client:
        resp = await client.post(path, headers=_headers(), json=payload)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("isSuccess", False):
            raise RuntimeError(f"Sage API error on POST {path}: {data.get('error')}")
        return data["value"]


async def get_articles() -> list[dict]:
    """GET /api/v1/articles — liste des articles, stock total et prix de vente, avec catalogues (cL_No1..4)."""
    return await api_get("/articles")


async def get_catalogues() -> list[dict]:
    """GET /api/v1/catalogues — hiérarchie des familles d'articles (4 niveaux : 0 à 3)."""
    return await api_get("/catalogues")


async def get_documents_facturation(
    date_debut: str,
    date_fin: str,
    types_document: list[int] = [6, 7],
) -> list[dict]:
    """
    POST /documents_facturation — factures sur une période.
    types_document : 6 = Facture, 7 = Facture comptabilisée (valeurs Sage standard).
    Dates au format 'YYYY-MM-DD'.
    """
    payload = {
        "numero": "", "reference": "", "codeClient": "", "intituleClient": "",
        "idRepresentant": None, "intituleRepresentant": "", "date": None,
        "typeDocument": None, "totalHT": None, "totalTTC": None, "resteAPayer": None,
        "tT_Periode": False, "dateDebut": date_debut, "dateFin": date_fin,
        "typesDocument": types_document, "sortField": None, "sortOrder": None,
    }
    return await api_post("/documents_facturation", payload)


async def get_lignes_document(num_document: str) -> list[dict]:
    """GET /lignes_document?numDocument=... — articles vendus pour un document donné."""
    return await api_get("/lignes_document", params={"numDocument": num_document})


async def get_recouvrement_client(code_client: str | None = None) -> list[dict]:
    """POST /recouvrement_client — factures impayées (tT_typeFiltre=1)."""
    payload = {
        "codeClient": code_client or "", "idRepresentant": None,
        "tT_Inclure_BL_BA_BR": True, "tT_typeFiltre": 1,
        "sortField": None, "sortOrder": "desc",
        "rC_NumClient": None, "rC_IntituleClient": None, "rC_Representant": None,
        "rC_Piece": None, "rC_Date": None, "rC_ModeReglement": None,
        "rC_Echeance": None, "rC_NumBanque_Cheque_Traite": None, "rC_EtatPiece": None,
        "rC_Intitule": None, "rC_Montant": 0, "rC_MontantAffecte": None, "rC_Solde": None,
    }
    return await api_post("/recouvrement_client", payload)
