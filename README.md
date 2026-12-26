# Immich-archiver

Kleine webapp om foto's uit Immich-telefoonaccounts te sorteren. Vanuit een fotoraster
selecteer je meerdere foto's en kies je:

- **Archiveren**: het origineel gaat naar de SMB-share (`<share>/<jaar>/immich/`), de checksum
  wordt gecontroleerd en pas daarna wordt de foto uit het telefoonaccount verwijderd.
- **Verwijderen**: de foto gaat naar de prullenbak van de eigenaar (30 dagen terug te zetten).

Bovenaan zet je één of meer accounts aan. Met meerdere aan komen hun foto's samen in één
tijdlijn, met per foto een gekleurde letter van de eigenaar. Elke actie gaat met de API-key van
de eigenaar van die foto, ook bij een gemengde selectie. Per account zie je alleen de eigen
foto's, geen foto's die een partner met dat account deelt. De keys blijven op de server.

## Installeren

1. Maak per telefoonaccount een API-key aan in Immich (Account-instellingen → API-sleutels),
   zie [Rechten van de API-keys](#rechten-van-de-api-keys).
2. Kopieer `docker-compose.yml` naar je server en vul in: `IMMICH_URL`, `ACCOUNTS`
   (`Naam:key,Naam:key`), het pad van de SMB-mount en `user:` (UID:GID van de mount,
   zie [SMB-mount en `user:`](#smb-mount-en-user)). Zet bij voorkeur ook `APP_PASSWORD`.
   Keys en wachtwoord kun je ook in een `.env` naast de compose zetten
   (`ACCOUNTS: ${ACCOUNTS}`); geef dat bestand `chmod 600`.
3. `docker compose up -d`
4. Open `http://<server>:8085` op je telefoon en kies "Zet op beginscherm".

`DRY_RUN` staat standaard aan: dan wordt er niets gekopieerd of verwijderd (gele balk in de app).
Controleer met `docker logs immich-archiver` en zet het daarna op `"false"`.

## Beveiliging

De app kan met de keys van de eigenaars foto's archiveren en verwijderen. Zet daarom minstens één van:

- `APP_PASSWORD`: inlogscherm met één wachtwoord. Na inloggen blijft de app een jaar ingelogd
  (cookie, ook als app op het beginscherm). Na 5 foute pogingen wordt dat IP 10 minuten geblokkeerd.
  Wachtwoord wijzigen logt alle apparaten uit. Uitloggen kan via "Uit" rechtsboven.
- `ALLOWED_NETWORKS`: alleen verzoeken uit deze subnetten (CIDR, komma-gescheiden) worden toegelaten.
  Staat de app achter een reverse proxy, dan ziet hij het IP van de proxy, niet van je telefoon.

Ook dan: zet de poort niet open naar internet. Zonder https gaat het wachtwoord onversleuteld over je
netwerk; gebruik voor toegang van buitenaf een VPN (zoals NetBird) of een reverse proxy met https.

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
| `APP_PASSWORD` | Wachtwoord voor de app; leeg = geen login |
| `ALLOWED_NETWORKS` | Toegestane subnetten, bijv. `192.168.188.0/24,10.30.30.0/24`; leeg = alles |
| `ACCESS_LOG` | `true` = elk HTTP-verzoek loggen (standaard uit, scheelt veel regels) |

## Rechten van de API-keys

Immich vraagt bij het aanmaken van een key welke rechten hij krijgt. Getest is met **all**.
De app gebruikt alleen deze endpoints, dus deze set zou moeten volstaan (nog niet los getest):

| Key | Rechten |
|---|---|
| Telefoonaccounts | `user.read` (eigen id, om gedeelde partnerfoto's te filteren), `asset.read` (zoeken, details), `asset.view` (thumbnails, video), `asset.download` (origineel), `asset.delete` (prullenbak) |
| Admin (optioneel) | `library.update` of het recht voor het scannen van bibliotheken, voor de scan na archiveren |

Werkt iets niet met de minimale set, dan zie je in de log `Immich gaf 403 voor ...`.

## SMB-mount en `user:`

De container moet kunnen schrijven op de share. Kijk wie de eigenaar is:

```
stat -c '%u:%g %a' /mnt/fotos
```

Zet die UID:GID bij `user:`. Is de mount `0:0` met rechten `0770` (gebruikelijk bij CIFS zonder
`uid=`/`gid=` opties), dan moet het `user: "0:0"` zijn. Netter is de share te mounten met
`uid=1000,gid=1000` in `/etc/fstab` en de container als `1000:1000` te draaien.

## Logs

`docker logs immich-archiver` toont per gearchiveerde of verwijderde foto het account, de
bestandsnaam en het asset-id, ook in `DRY_RUN`. Fouten van Immich (een ontbrekende thumbnail,
een verlopen key, een time-out) geven één korte regel, geen traceback.

## Updates

Bij elke push naar `main` bouwt GitHub Actions een image naar
`ghcr.io/wiliezwagerman/immich-archiver:latest` (amd64 + arm64), en wekelijks opnieuw voor
beveiligingsupdates van het basisimage. Watchtower in de compose haalt elke nacht om 04:00
het nieuwste image op en herstart de app alleen als er iets veranderd is.
