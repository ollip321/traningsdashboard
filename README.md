# Träningsdashboard: Garmin + Fitbit Air

En liten app som körs på din egen dator. Den hämtar data från **Garmin Connect** (Forerunner 245 Music) och **Google Health** (Fitbit Air) och bygger en dashboard (`dashboard.html`) med:

- **Träningsbelastning:** TRIMP per pass, fitness/trötthet/form (CTL/ATL/TSB) och akut:kronisk kvot (ACWR)
- **Återhämtning och sömn:** HRV-trend mot ditt eget normalintervall, vilopuls mot baslinje, sömnstadier och en sammanvägd beredskapssiffra
- **Loppprognoser:** 5 km till maraton enligt Riegel (från dina bästa insatser) och Daniels VDOT (från klockans VO2max), plus hur maratonprognosen utvecklas över tid

Allt sparas lokalt i mappen `data/`. Inget skickas någon annanstans.

## Snabbstart

Du behöver Python 3.9 eller senare. Inga extra paket behövs.

```
python app.py demo
```

Det bygger en dashboard med påhittad data, så att du ser hur den ser ut innan du har fixat nycklarna.

## 1. Garmin (ca 2 minuter)

1. Logga in på Garmin Connect i webbläsaren och gå till **Inställningar → Personal API Key** (https://connect.garmin.com/app/settings/personalApiToken).
2. Klicka **Create Key**, godkänn villkoren och välj hur länge nyckeln ska gälla.
3. Kopiera nyckeln direkt, för den visas bara en gång.

## 2. Fitbit Air via Google Health API (ca 10 minuter)

Fitbit Web API stängdes av 2 november 2026. Ersättaren är Google Health API, och du behöver ett eget litet Google Cloud-projekt för den:

1. Gå till https://developers.google.com/health/setup och klicka på knappen som aktiverar Google Health API och skapar ett OAuth-klient-ID. Du kan också göra det manuellt i https://console.cloud.google.com.
2. Under **OAuth consent screen / Google Auth Platform**:
   - User type: **External**, Publishing status: **Testing**
   - Lägg till din egen Google-adress under **Test users**
   - Under **Data Access**, lägg till scopes för Google Health API: `sleep.readonly`, `health_metrics_and_measurements.readonly` och `activity_and_fitness.readonly`
3. Under **Clients**, skapa ett klient-ID av typen **Desktop app** och kopiera *Client ID* och *Client secret*.

Google kräver ingen granskning så länge appen bara har ett fåtal testanvändare (taket är 100), och här är det bara du.

> **Obs:** För appar i testläge går Googles inloggning ut efter ungefär 7 dagar. Då säger appen till, och du kör `python app.py login-google` igen.

## 3. Konfigurera

Kopiera `config.example.json` till `config.json` och fyll i:

```json
{
  "garmin_api_key": "din-garmin-nyckel",
  "google": { "client_id": "....apps.googleusercontent.com", "client_secret": "..." },
  "max_hr": 195,
  "rest_hr": 50,
  "sex": "male"
}
```

- `max_hr`: din maxpuls. Om du lämnar den tom används den högsta pulsen i dina pass. Ett uppmätt värde är bättre.
- `rest_hr`: används bara om en dag saknar vilopuls.
- `sex`: `male` eller `female`, styr TRIMP-formelns konstanter.

## 4. Kör

```
python app.py login-google        # första gången (öppnar webbläsaren)
python app.py sync --days 365     # första synken, hämtar ett år bakåt
python app.py                     # sedan: synka det nya och öppna dashboarden
```

Efter första gången hämtas bara de senaste dagarna. Kör `python app.py` när du vill uppdatera, eller schemalägg det (Aktivitetsschemaläggaren på Windows, `cron` eller Genvägar på Mac).

## Filer

| Fil | Vad den gör |
|---|---|
| `app.py` | Kommandon: sync, dashboard, demo, login-google |
| `sources.py` | Anropen till Garmin Personal API och Google Health API |
| `metrics.py` | Alla beräkningar (TRIMP, CTL/ATL/TSB, ACWR, HRV-baslinje, prognoser) |
| `dashboard_template.html` | Utseendet. Diagrammen ritas med Chart.js, så webbläsaren behöver internet när du öppnar dashboarden |
| `config.json`, `tokens.json` | Dina nycklar. Dela dem inte och lägg dem inte på GitHub (`.gitignore` utesluter dem redan) |

## Bra att veta

- **Forerunner 245 mäter inte HRV-status**, så HRV och sömn tas från Fitbit Air, som du dessutom bär på natten. Har en dag data från båda källorna föredras Fitbit Air för vilopuls, HRV och sömn. Garmin används för passen och VO2max.
- **Det här är första versionen mot helt nya API:er.** Garmins Personal API kom i oktober 2026 och Google Health API i år. Om ett anrop misslyckas skriver appen ut felet för just den datatypen och fortsätter med resten. Skicka felmeddelandet till mig så justerar vi.
- **Gränser för datumintervall:** Garmin tillåter högst 31 dagar per anrop för sömn och Body Battery, och högst ett år för dagsammanfattningar. Appen delar upp anropen automatiskt.
- **Strava behövs inte.** Passen kommer direkt från Garmin. Strava kan läggas till senare om du vill ha segment eller kudos.
- **Råa .FIT-filer:** `sources.Garmin.download_activity(id)` hämtar originalfilen (en zip). Den används inte än, men den är grunden för analyser per varv, till exempel pulsdrift och aerob effektivitet.

## Om beräkningarna

Se rutan "Om beräkningarna" längst ner i dashboarden. Kort sagt:

- TRIMP enligt Banister (1991). CTL/ATL är exponentiellt viktade medel med tidskonstanterna 42 och 7 dagar.
- ACWR är omdiskuterat (se t.ex. Impellizzeri m.fl. 2020), så använd det som en trend och inte som ett riskmått.
- HRV-trenden följer Plews m.fl.: 7-dagars rullande ln(RMSSD) mot ett individuellt normalintervall (60 dagar, ±0,5 SD).
- "Beredskap" är en egen enkel sammanvägning av z-värden och inget validerat mått.
