---
Template versie: v1
Datum introductie: 2026-10-28
Laatste update: 2026-10-28
Auteur(s): Test Auteur
Reviewer(s): Test Reviewer
pull request log:
  - https://example.com/pull/4
---

## Toon de gemiddelde sterren

### %% fold %% #GET /groups/{groupId}/trends/{userId}/mood

**Beschrijving**
Vraag de sterren op die een gebruiker heeft ingevoerd.

> [!Caution] Sterren worden altijd weergegeven in een schaal van 0 tot 10.

**Toegang:** 
- Gebruiker moet toegang hebben tot de groep
- `COACH`: Toegang tot elke gebruiker in de groep

**Path parameters:**

| Parameter naam | Parameter type | Toelichting                            |
| -------------- | -------------- | -------------------------------------- |
| groupId        | Long           |                                        |
| userId         | Long           | `@me` refereert naar huidige gebruiker |
| removedId      | Long           | bestaat niet meer                      |

**Query parameters:**

| Parameter naam | Parameter type | Verplicht | Toelichting |
| -------------- | -------------- | --------- | ----------- |
| fromDate       | date           | ja        |             |
| toDate         | date           | ja        |             |

Beide data zijn verplicht.

**Voorbeeld request:**
```
https://scrumd.app/api/groups/2/trends/@me/mood?fromDate=2026-09-01&toDate=2026-10-28
```

**Voorbeeld response:**
```json
{
  "average": 8, // gemiddelde
  "count": 23
}
```

**Response status codes:**

| Http code | Error code | Toelichting |
| --------- | ---------- | ----------- |
| 200 | - | succesvol request |
| 401 | NOT_AUTHORIZED | |
| 404 | USER_NOT_FOUND | |
| 418 | TEAPOT | handmatig toegevoegd |

## Gepland: export

### %% fold %% #GET /groups/{groupId}/trends/export

**Beschrijving:**
Nog niet gebouwd.
