# Website WTC Zonnebeke

Openbare website van wielertoeristenclub WTC Zonnebeke vzw, met een beheeromgeving voor het bestuur.

- **Techniek:** Python 3.13, Django 5.2, Wagtail 7.4 (CMS), SQLite, Gunicorn, WhiteNoise.
- **Hosting:** één Docker-container (app + database) op een Raspberry Pi met Portainer, achter een Cloudflare Tunnel.
- **Aanmelden beheer:** Microsoft 365 (Entra ID). Rollen *Beheerder* en *Stockbeheerder* stel je in via Instellingen > Toegang.
- **Geen cookiebanner nodig:** enkel strikt noodzakelijke cookies, geen tracking, YouTube laadt pas na een klik.
- **Handleidingen:** [handleiding beheer](docs/handleiding-beheer.md) en [technische referentie](docs/technische-referentie.md). Werk ze bij bij elke wijziging die beheer of installatie raakt.

## Fasering

1. Basis en inhoud: pagina's, huisstijl, sponsors, clubreglement, QR-infopagina, contactformulier, SSO, Docker.
2. Cyql: clubkalender, klassement, ledenlijst voor lidcontrole.
3. Webshop en stockbeheer met Stripe, mobiele stockomgeving (PWA).
4. Formulierenbouwer en inschrijvingen. **(deze versie)**
5. Livegang op wtc-zonnebeke.be.

## Installatie op de Raspberry Pi

### 1. Microsoft 365: app-registratie

1. Ga naar [Entra admin center](https://entra.microsoft.com) > *Applications* > *App registrations* > *New registration*.
2. Naam: `WTC Website`. Account types: *Accounts in this organizational directory only*.
3. Redirect URI: platform *Web*, adres `https://www.wtc-zonnebeke.be/admin/login/callback/` (en eventueel ook het oude `https://www.wtczonnebeke.be/admin/login/callback/`)
   (voeg later ook `https://www.wtc-zonnebeke.be/admin/login/callback/` toe bij de overstap).
4. Noteer de **Application (client) ID**.
5. *Certificates & secrets* > *New client secret*. Kopieer de **Value** meteen; die zie je maar één keer.
6. *API permissions*:
   - Microsoft Graph > *Delegated* > `openid`, `profile`, `email`, `User.Read` (standaard al aanwezig).
   - Microsoft Graph > *Application* > `Mail.Send`, en klik op *Grant admin consent*.
7. Beperk `Mail.Send` tot de mailbox info@wtc-zonnebeke.be, anders mag de app vanuit elke mailbox mailen.
   In Exchange Online PowerShell:
   ```powershell
   New-ApplicationAccessPolicy -AppId <client-id> -PolicyScopeGroupId info@wtc-zonnebeke.be `
     -AccessRight RestrictAccess -Description "WTC Website mag enkel als info@ mailen"
   ```

### 2. Portainer: stack

1. *Stacks* > *Add stack* > *Repository*, repository `https://github.com/ThomasMidgley/WTCZonnebeke`, compose-pad `docker-compose.yml`.
2. Is de repository of het image privé, voeg dan onder *Registries* `ghcr.io` toe met je GitHub-gebruikersnaam
   en een *personal access token* met het recht `read:packages`.
3. Vul de variabelen in volgens [.env.example](.env.example). Minstens `SECRET_KEY`, `AZURE_CLIENT_ID` en `AZURE_CLIENT_SECRET`.
4. Deploy. Bij de eerste start maakt de container zelf de database en alle startinhoud aan.
5. Wil je automatisch bijwerken bij een nieuwe versie: zet in de stack *GitOps updates* of een *webhook* aan.

Alle gegevens (database, foto's, back-ups) staan in het volume `wtc-data` (`/data` in de container).
Elke nacht om 02.30 uur komt er een back-up (één zip met database en media) in `/data/backups` en, als ingesteld bij Instellingen > Integraties, in een SharePoint-map (30 dagelijkse en 12 maandelijkse). Terugzetten: `python manage.py restore_backup --lijst`, zie `docs/technische-referentie.md`.

### 3. Cloudflare Tunnel

De website zit in hetzelfde Docker-netwerk als je cloudflared-container (standaard `tunnel`;
een andere naam stel je in met `TUNNEL_NETWORK`). Er staat geen poort open op de Pi.

In *Cloudflare Zero Trust* > *Networks* > *Tunnels* > je bestaande tunnel > *Public hostnames*, voeg toe:

| Subdomain | Domain | Service |
| --- | --- | --- |
| `www` | `wtc-zonnebeke.be` | `http://wtc-website:8000` |
| (leeg) | `wtc-zonnebeke.be` | `http://wtc-website:8000` |
| `www` | `wtczonnebeke.be` | `http://wtc-website:8000` (oud domein, stuurt door; houden tot het vervalt) |
| (leeg) | `wtczonnebeke.be` | `http://wtc-website:8000` (idem) |

Optioneel en aangeraden: *Access* > *Applications* > *Self-hosted* voor `www.wtc-zonnebeke.be/admin`,
met Microsoft Entra ID als login. Dan ziet niemand buiten de club zelfs het aanmeldscherm.

### 4. Cyql

1. In het [Cyql-dashboard](https://dashboard.cyql.app) > *Settings* > *API* > *New API key*. Kopieer de sleutel meteen.
2. Zet hem in de stack als `CYQL_API_KEY` en klik *Update the stack*.
3. Elke nacht haalt de site de komende ritten en activiteiten, de klassementen en de goedgekeurde leden op,
   op het uur bij *Cyql* > *Instellingen*.
4. Alles over Cyql staat in het menu **Cyql** (tussen Rapporten en Instellingen, enkel voor beheerders):
   - *Klassementen*: kies welke klassementen op de website komen (en in welke volgorde).
     Verborgen klassementen kosten geen API-budget.
   - *Leden*: de ledenlijst voor de lidcontrole (enkel lezen).
   - *Synchronisaties*: het verslag van elke sync, met het resterende weekbudget.
   - *Nu synchroniseren*: meteen ophalen, bv. na een wijziging in Cyql.
   - *Instellingen*: uur van de sync, uitnodigingslink voor de app, link naar een activiteit.

GPX-bestanden van ritten lopen via de website (`/gpx/<rit>/`), zodat ze als bestand downloaden
in plaats van als XML te openen.

Handig in de console van de container (Portainer > container > *Console*):

| Commando | Wat |
| --- | --- |
| `python manage.py cyql_sync` | Nu synchroniseren |
| `python manage.py cyql_schema` | Toont het schema van de API. **Duur**: enkel gebruiken als het weekbudget het toelaat |

Cyql rekent met een budget: 200 per vraag en 5.000 per week voor de hele club (reset maandag).
Eén sync kost ongeveer 300 (met één getoond klassement). De site vraagt daarom alles één keer per nacht op en toont bezoekers
enkel wat in de eigen database staat. Op het klassement staan standaard enkel voornaam en initiaal;
volledige namen zet je aan op de pagina Klassement.

### 5. Stripe (webshop)

1. In het [Stripe-dashboard](https://dashboard.stripe.com): zet bij *Instellingen > Betaalmethodes* Bancontact, kaarten,
   Apple Pay en Google Pay aan. Zet bij *Instellingen > Openbare gegevens* de afschriftomschrijving op `WTC ZONNEBEKE`.
   De vzw is niet btw-plichtig: geen btw instellen.
2. *Ontwikkelaars > Webhooks > Eindpunt toevoegen*: URL `https://<jouw domein>/stripe/webhook/` met de events
   `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`
   en `checkout.session.expired`.
3. Zet de geheime sleutel (`sk_...`) in `STRIPE_SECRET_KEY` en het ondertekeningsgeheim van de webhook (`whsec_...`)
   in `STRIPE_WEBHOOK_SECRET`, als variabelen van de stack in Portainer. Nooit in Git of in de admin.
   Test eerst met de testsleutels (`sk_test_...`) en testkaart 4242 4242 4242 4242.

Stock: *in de kast* daalt pas bij **Geleverd**. Wie afrekent, houdt de maten 30 minuten vast; een betaalde bestelling
blijft gereserveerd tot ze geleverd is. Niet betaald of verlopen: de reservatie vervalt vanzelf. Vier weken na de mail
"ligt klaar" kan de stockbeheerder een bestelling op *niet afgehaald* zetten. Elke wijziging komt in het logboek.

De stockbeheerder (rol in *Instellingen > Toegang*) opent `/stock/` op de gsm en kiest *Toevoegen aan startscherm*.
De sessie blijft 30 dagen geldig.

### 6. Formulieren en inschrijvingen

- **Formulieren** (menu Formulieren): vragen van het type tekst, e-mail, gsm (wordt +32...), datum en meerkeuze.
  Sprongregel: "als het antwoord X is, ga naar vraag nr. Y" (0 = einde). Het formulier staat op `/formulier/<code>/`,
  is niet gelinkt en niet geïndexeerd. Antwoorden bekijk je online of exporteer je naar Excel.
- **Events en inschrijvingen** (Webshop > Artikels, soort *Event of inschrijving*): geen stock, wel een maximum aantal
  plaatsen, een einddatum, een hogere prijs vanaf een datum en extra vragen via een formulier. Deelnemerslijst en
  Excel-export via de link in de kolom *deelnemers*.
- **Lidgeld** (rubriek Lidgeld, soort *Lidgeld*): 1e aansluiting, 2e aansluiting en gratis gezinsaansluiting.
  Eén aansluiting per persoon, met de gegevens uit het formulier *Lidgeld* (rijksregisternummer wordt gecontroleerd).
  Een artikel met *enkel samen met een 1e aansluiting* kan pas afgerekend worden als er ook een 1e aansluiting in het
  mandje zit. Elke aansluiting komt als antwoord bij Formulieren > Lidgeld; daar vink je *Geregistreerd bij VWB* en
  *Betaald aan VWB* af en exporteer je naar Excel. Na betaling krijgt de besteller de uitnodigingslink uit
  Cyql > Instellingen. Zet de datum van de prijsverhoging elk jaar op 1 december.
- Vraagtype *Rijksregisternummer* en *afvinken door de beheerder* (één vakje per lijn) werken in elk formulier.
- Botbescherming op het contactformulier en alle formulieren (`apps/core/antispam.py`): onzichtbare valstrik,
  tijdscontrole (niet binnen 3 seconden versturen) en optioneel Cloudflare Turnstile via `TURNSTILE_SITE_KEY` en
  `TURNSTILE_SECRET_KEY` in de stack (beide nodig).

### 7. E-mails

Alle automatische mails staan in het menu **E-mails** (enkel beheerders): wanneer ze vertrekken, naar wie, en of er
een kopie naar de club gaat. Onderwerp, tekst boven en tekst onder pas je daar aan, met invulvelden zoals `{naam}`
en `{bestelnummer}`; het middenstuk (bestelling, antwoorden, links) vult de website zelf in. Met *Voorbeeld bekijken*
en *Testmail naar mij* controleer je een wijziging voor je ze opslaat. Het kopie-adres staat bij Instellingen >
Clubgegevens. *Verstuurde mails* toont de laatste 90 dagen, met *Opnieuw versturen* bij een mislukte mail.
Rijksregisternummers komen nooit voluit in een mail. Welke mails er bestaan, staat in `apps/mails/registry.py`.

### 8. Eerste keer aanmelden

Ga naar `https://www.wtc-zonnebeke.be/admin/` en meld je aan met info@wtc-zonnebeke.be.
Onder **Instellingen** vind je: Huisstijl, Clubgegevens, Clubreglement, Vzw-statuten, Integraties, Toegang en QR-info pijltjes.
Sponsors beheer je via het menu **Sponsors**.

**Noodtoegang** als Microsoft 365 niet werkt: zet `ALLOW_PASSWORD_LOGIN=1`, open in Portainer een console in de container en voer
`python manage.py createsuperuser` uit. Zet het daarna weer op `0`.

## Ontwikkelen

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DEBUG=1
python manage.py migrate
python manage.py seed_site
python manage.py createsuperuser   # lokaal, met ALLOW_PASSWORD_LOGIN=1
python manage.py runserver
python manage.py test apps
```

Inhoud aanpassen gebeurt in de beheeromgeving, niet in de code. `seed_site` maakt enkel aan wat nog niet bestaat.

## Structuur

| Map | Inhoud |
| --- | --- |
| `config/` | Django-instellingen en URL's |
| `apps/core/` | Instellingen (huisstijl, clubgegevens, toegang, ...), sponsors, QR-pagina, e-mail via Graph, back-up |
| `apps/pages/` | Paginatypes van Wagtail (home, bestuur, evenement, contact, ...) |
| `apps/accounts/` | Aanmelden via Microsoft 365 en rollen |
| `templates/`, `static/` | HTML, CSS (geen framework) en een klein script voor de YouTube-film |
| `seed/` | Startinhoud: gecorrigeerd clubreglement, originele bijlagen, productfoto's |
