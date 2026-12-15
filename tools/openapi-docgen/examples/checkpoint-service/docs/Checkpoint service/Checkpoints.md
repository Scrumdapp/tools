---
Template versie: v1
Datum introductie: 2026-12-15
Laatste update: 2026-12-15
Auteur(s): openapi-docgen
Reviewer(s):
pull request log:
---

## Get checkpoints

### %% fold %% #GET /groups/{groupId}/checkpoints

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Query parameters:**

| Parameter naam | Parameter type | Verplicht | Toelichting |
| -------------- | -------------- | --------- | ----------- |
| session        | Long           | Nee       |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/checkpoints
```

**Voorbeeld response:**
```json
[
  {
    "id": 1,
    "sessionId": 1,
    "groupUser": 1,
    "presence": "ON_TIME",
    "impediment": "string",
    "stars": 1,
    "comment": "string"
  }
]
```

**Response status codes:**

| Http code | Error code            | Toelichting       |
| --------- | --------------------- | ----------------- |
| 200       | -                     | succesvol request |
| 400       | BAD_REQUEST           |                   |
| 401       | NOT_AUTHORIZED        |                   |
| 403       | ACCESS_DENIED         |                   |
| 404       | NOT_FOUND             |                   |
| 500       | INTERNAL_SERVER_ERROR |                   |
| 503       | SERVICE_UNAVAILABLE   | service is down   |

## Patch checkpoint

### %% fold %% #PATCH /groups/{groupId}/checkpoints

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/checkpoints
```

**Request body:**

| Request veld | Veld type | Verplicht | Validatie                                                                      |
| ------------ | --------- | --------- | ------------------------------------------------------------------------------ |
| userId       | Long      | Ja        |                                                                                |
| sessionId    | Long      | Ja        |                                                                                |
| presence     | String    | Nee       | patroon: `ON_TIME\|ABSENT\|LATE\|VERIFIED_LATE\|VERIFIED_ABSENT\|ONLINE\|SICK` |
| impediment   | String    | Nee       | max 2000                                                                       |
| stars        | Int       | Nee       | min 0, max 10                                                                  |
| comment      | String    | Nee       | max 2000                                                                       |

**Voorbeeld request body:**
```json
{
  "userId": 1,
  "sessionId": 1,
  "presence": "string",
  "impediment": "string",
  "stars": 1,
  "comment": "string"
}
```

**Voorbeeld response:**
```json
{
  "id": 1,
  "sessionId": 1,
  "groupUser": 1,
  "presence": "ON_TIME",
  "impediment": "string",
  "stars": 1,
  "comment": "string"
}
```

**Response status codes:**

| Http code | Error code            | Toelichting       |
| --------- | --------------------- | ----------------- |
| 200       | -                     | succesvol request |
| 400       | BAD_REQUEST           |                   |
| 401       | NOT_AUTHORIZED        |                   |
| 403       | ACCESS_DENIED         |                   |
| 404       | NOT_FOUND             |                   |
| 500       | INTERNAL_SERVER_ERROR |                   |
| 503       | SERVICE_UNAVAILABLE   | service is down   |
