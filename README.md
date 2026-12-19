# Immich-archiver

Kleine webapp om foto's uit Immich-telefoonaccounts te sorteren. Vanuit een fotoraster
selecteer je meerdere foto's en kies je:

- **Archiveren**: het origineel gaat naar de SMB-share (`<share>/<jaar>/immich/`), de checksum
  wordt gecontroleerd en pas daarna wordt de foto uit het telefoonaccount verwijderd.
- **Verwijderen**: de foto gaat naar de prullenbak van de eigenaar (30 dagen terug te zetten).

Werkt per account (bovenaan wisselen), ook voor foto's van je partner, omdat elke actie met
de API-key van de eigenaar wordt uitgevoerd. De keys blijven op de server.

## Installeren

1. Maak per telefoonaccount een API-key aan in Immich (Account-instellingen → API-sleutels).
2. Kopieer `docker-compose.yml` naar je server en vul in: `IMMICH_URL`, `ACCOUNTS`
   (`Naam:key,Naam:key`), het pad van de SMB-mount en `user:` (UID:GID van de mount).
3. `docker compose up -d`
4. Open `http://<server>:8085` op je telefoon en kies "Zet op beginscherm".

`DRY_RUN` staat standaard aan: dan wordt er niets gekopieerd of verwijderd (gele balk in de app).
Controleer met `docker logs immich-archiver` en zet het daarna op `"false"`.

Gebruik de app alleen binnen je eigen netwerk of via een VPN: er is geen login.

## Instellingen

| Variabele | Betekenis |
|---|---|
| `IMMICH_URL` | Adres van de Immich-server |
| `ACCOUNTS` | `Naam:api-key`, komma-gescheiden |
| `ARCHIVE_ROOT` | Pad in de container van de share (standaard `/archive`) |
| `SUBFOLDER` | Map binnen elk jaar (standaard `immich`) |
| `ADMIN_API_KEY` + `EXTERNAL_LIBRARY_ID` | Optioneel: scan van de externe bibliotheek na archiveren |
| `FORCE_DELETE` | `true` = gearchiveerde foto's direct definitief weg |
| `DRY_RUN` | `true` = alleen loggen |

## Updates

Bij elke push naar `main` bouwt GitHub Actions een image naar
`ghcr.io/wiliezwagerman/immich-archiver:latest` (amd64 + arm64), en wekelijks opnieuw voor
beveiligingsupdates van het basisimage. Watchtower in de compose haalt elke nacht om 04:00
het nieuwste image op en herstart de app alleen als er iets veranderd is.
