---
Template versie: v1
Datum introductie: 2026-12-15
Laatste update: 2026-12-15
Auteur(s): openapi-docgen
Reviewer(s):
pull request log:
---

## Get sessions between dates

### %% fold %% #GET /groups/{groupId}/sessions

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Query parameters:**

| Parameter naam | Parameter type | Verplicht | Toelichting        |
| -------------- | -------------- | --------- | ------------------ |
| onlyActive     | Boolean        | Nee       |                    |
| date           | Date           | Nee       | Format: YYYY-MM-DD |
| from           | Date           | Nee       | Format: YYYY-MM-DD |
| to             | Date           | Nee       | Format: YYYY-MM-DD |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/sessions
```

**Voorbeeld response:**
```json
[
  {
    "id": 1,
    "startTime": "string",
    "duration": 1,
    "groupId": 1,
    "ownerId": 1,
    "name": "string"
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

## Create session

### %% fold %% #POST /groups/{groupId}/sessions

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/sessions
```

**Request body:**

| Request veld | Veld type | Verplicht | Validatie                            |
| ------------ | --------- | --------- | ------------------------------------ |
| duration     | Int       | Nee       |                                      |
| name         | String    | Ja        | max 32, patroon: `^[a-zA-Z0-9 \-]*$` |

**Voorbeeld request body:**
```json
{
  "duration": 1,
  "name": "string"
}
```

**Voorbeeld response:**
```json
{
  "id": 1,
  "startTime": "string",
  "duration": 1,
  "groupId": 1,
  "ownerId": 1,
  "name": "string"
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

## Get recent sessions

### %% fold %% #GET /groups/{groupId}/sessions/dates

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Query parameters:**

| Parameter naam | Parameter type | Verplicht | Toelichting |
| -------------- | -------------- | --------- | ----------- |
| limit          | Int            | Nee       |             |
| month          | String         | Nee       |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/sessions/dates
```

**Voorbeeld response:**
```json
{
  "fromDate": "2026-01-01",
  "toDate": "2026-01-01",
  "dates": [
    {
      "date": "2026-01-01",
      "sessions": [
        1
      ]
    }
  ]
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

## Get months with sessions

### %% fold %% #GET /groups/{groupId}/sessions/months

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/sessions/months
```

**Voorbeeld response:**
```json
[
  "string"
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

## Get session

### %% fold %% #GET /groups/{groupId}/sessions/{sessionId}

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |
| sessionId      | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/sessions/1
```

**Voorbeeld response:**
```json
{
  "id": 1,
  "startTime": "string",
  "duration": 1,
  "groupId": 1,
  "ownerId": 1,
  "name": "string"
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
