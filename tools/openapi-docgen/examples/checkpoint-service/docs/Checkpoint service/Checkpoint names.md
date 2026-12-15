---
Template versie: v1
Datum introductie: 2026-12-15
Laatste update: 2026-12-15
Auteur(s): openapi-docgen
Reviewer(s):
pull request log:
---

## Get checkpoint names

### %% fold %% #GET /groups/{groupId}/checkpoints/names

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/checkpoints/names
```

**Voorbeeld response:**
```json
{
  "checkpointNames": [
    "string"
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

## Put checkpoint name

### %% fold %% #PUT /groups/{groupId}/checkpoints/names

**Beschrijving:**

**Toegang:**

**Path parameters:**

| Parameter naam | Parameter type | Toelichting |
| -------------- | -------------- | ----------- |
| groupId        | Long           |             |

**Voorbeeld request:**
```
https://scrumd.app/api/groups/1/checkpoints/names
```

**Request body:**

| Request veld    | Veld type    | Verplicht | Validatie |
| --------------- | ------------ | --------- | --------- |
| checkpointNames | List<String> | Ja        |           |

**Voorbeeld request body:**
```json
{
  "checkpointNames": [
    "string"
  ]
}
```

**Voorbeeld response:**
```json
{
  "checkpointNames": [
    "string"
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
