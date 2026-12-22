# Van GoPro-clips naar één YouTube-video met overlay

Dit is de complete route voor een rit die uit meerdere GoPro-clips bestaat (bijvoorbeeld `ride0134.MP4`,
`ride0135.MP4`, `ride0137.MP4`): één 4K-video met datum/tijd, snelheid, straatnaam en een meebewegende kaart.

![Eindresultaat](../examples/2026-12-ride-4k-overview.jpg)

Op ware grootte (4K) – linksboven tijd en snelheid, linksonder de locatie, rechtsboven de kaart:

![Details](../examples/2026-12-ride-4k-details.jpg)

## In het kort

| Stap | Wat | Commando | Duur (rit van 2u14) |
|---|---|---|---|
| 1 | GPS uit elke clip halen | `gopro-to-gpx.py` | paar minuten |
| 2 | GPS van de clips samenvoegen | `merge_gpx.py` | seconden |
| 3 | Straatnamen opzoeken (offline, Photon) | `run_process.bat` | ~10–30 min |
| 4 | Controleren of alles synchroon loopt | `gopro-snapshot.py` | paar minuten |
| 5 | Volledige video renderen | `gopro-render.py` | ~2 uur (≈ realtime) |
| 6 | Uploaden naar YouTube + beschrijving maken | `list-unique-locations.py` | seconden |

De clips hoeven **niet** eerst samengevoegd te worden: stap 5 plakt ze zelf aan elkaar.

## Benodigdheden

- Python met deze repository geïnstalleerd (zie [windows.md](windows.md))
- `ffmpeg` en `ffprobe` in het pad
- Docker Desktop, voor de offline straatnamen (stap 3)
- Een NVIDIA-videokaart voor het snelle `youtube-4k`-profiel (zonder kan ook, zie [Opties](#opties))
- Font: op Windows staat Roboto meestal niet, gebruik `--font arial.ttf`

Alle voorbeelden gaan ervan uit dat je in de map met de clips staat, bijvoorbeeld
`C:\GoPro\100GOPRO-Rondom-Lelystad`, en dat `REPO` naar deze repository wijst.

## Stap 1 – GPS uit elke clip

```shell
py REPO/bin/gopro-to-gpx.py ride0134.MP4 ride0134.gpx
py REPO/bin/gopro-to-gpx.py ride0135.MP4 ride0135.gpx
py REPO/bin/gopro-to-gpx.py ride0137.MP4 ride0137.gpx
```

## Stap 2 – Samenvoegen

Geef de GPX-bestanden in **dezelfde volgorde** als de video's:

```shell
py REPO/dockerGeoReverse/merge_gpx.py ride0134.gpx ride0135.gpx ride0137.gpx -o ride.gpx
```

`merge_gpx.py` kijkt naar de lengte van de `.MP4` naast elke GPX en zet elke clip precies op het moment dat
zijn video begint. (Oudere versies lieten 1 seconde gat per clip, waardoor de overlay na elke clipgrens
verder achter ging lopen.) De pauzes tussen de clips vallen weg: de video is één doorlopende rit.

## Stap 3 – Straatnamen (Photon, offline)

1. Zet in `dockerGeoReverse/.env` de map en de bestanden:

   ```ini
   VIDEO_DIR=C:\GoPro\100GOPRO-Rondom-Lelystad
   VIDEO_FILE=ride.gpx
   OUTPUT_FILE=ride.csv
   ```

2. Start `dockerGeoReverse/run_process.bat` (of `run_process.ps1`). Dit start Photon, wacht tot het klaar is,
   zoekt voor elk GPS-punt straat, wijk, plaats, stad en provincie op en schrijft `ride.csv`.
   De eerste keer moet Photon de kaart van Nederland importeren; dat duurt lang.

Meer over de Photon-container: [dockerGeoReverse/README.md](../dockerGeoReverse/README.md).

Heb je al een `ride.csv` van een oude samengevoegde GPX? Dan hoeft Photon niet opnieuw:

```shell
py REPO/dockerGeoReverse/retime_csv.py ride_oud.gpx ride.gpx ride_oud.csv ride.csv
```

## Stap 4 – Snapshot: klopt alles?

Rendert alleen een paar korte stukjes, zodat je in een paar minuten ziet of snelheid, kaart en straatnaam
gelijk lopen met het beeld (en het geluid):

```shell
py REPO/bin/gopro-snapshot.py --use-gpx-only --gpx ride.gpx --csv ride.csv --overlay-size 3840x2160 --units-speed kph --units-distance km --font arial.ttf --at 5,35,60,85,55:03 --length 15 snapshots --videos ride0134.MP4 ride0135.MP4 ride0137.MP4
```

Open daarna `snapshots/index.html`: per moment het videobeeld, de overlay en de combinatie, met de data
eronder. Zet ook een snapshot vlak na elke clipgrens (hier `55:03`): daar gaat het als eerste mis.

## Stap 5 – De volledige video

```shell
py REPO/bin/gopro-render.py --use-gpx-only --gpx ride.gpx --csv ride.csv --overlay-size 3840x2160 --units-speed kph --units-distance km --font arial.ttf --profile youtube-4k --low-priority ride-overlay.mp4 --videos ride0134.MP4 ride0135.MP4 ride0137.MP4
```

Resultaat: `ride-overlay.mp4`, 4K60, H.264 ~60 Mbit/s, met het geluid van de clips (ongeveer 60 GB voor 2u14).
Tijdens het renderen staan de stukken in `ride-overlay.mp4.chunks\`; aan het eind worden ze zonder
kwaliteitsverlies aan elkaar geplakt en verdwijnen ze. Zorg voor ongeveer 2× de eindgrootte aan vrije ruimte.

### Pauzeren, langzamer, stoppen

In het venster waar hij draait:

| Toets | Effect |
|---|---|
| `p` of spatie | pauze / verder |
| `-` en `+` | langzamer / sneller (max, 8x, 4x, 2x, 1x, 0.5x, 0.25x realtime) |
| `q` | stoppen (later verder) |

Of – ook als hij op de achtergrond draait – schrijf een woord in `ride-overlay.mp4.chunks\control.txt`:

```powershell
Set-Content ride-overlay.mp4.chunks\control.txt "pause"
```

`pause`, `resume`, `speed 0.5`, `speed max` of `stop`. Gamen terwijl hij rendert? Zet hem op `pause`.

Gestopt, gecrasht of pc herstart? **Start hetzelfde commando opnieuw**: klaar stukken worden gecontroleerd en
overgeslagen. Andere instellingen (layout, profiel, data) weigert hij, zodat je geen mengvideo krijgt;
`--restart` begint opnieuw.

## Stap 6 – YouTube

Upload `ride-overlay.mp4` direct. Het `youtube-4k`-profiel volgt
[YouTube's aanbevolen uploadinstellingen](https://support.google.com/youtube/answer/1722171) voor 2160p 60fps.
YouTube maakt de 4K-versie pas enkele uren na de upload beschikbaar; eerst verschijnen lagere resoluties.

### Beschrijving: plaatsen, buurten, straten en hoofdstukken

```shell
py REPO/list-unique-locations.py ride.csv --chapters -o beschrijving.txt
```

`beschrijving.txt` bevat, klaar om te plakken:

- **hoofdstukken**: een tijdstempel per buurt waar je minstens 30 seconden bent (`--min-chapter 60` voor
  minder hoofdstukken). YouTube maakt daar automatisch hoofdstukken van in de tijdbalk.
- alle **steden, wijken, buurten en straten**, in de volgorde van de rit (`--sort` voor alfabetisch)

Een YouTube-beschrijving mag maximaal 5000 tekens zijn. Te lang? Laat de straten weg met `--no-streets`.

```text
Chapters:
0:00 Regenboogbuurt, Almere
1:59 Eilandenbuurt, Almere
...
40:26 Flevopoort 3, Lelystad
...

Streets:
- Prismastraat
- ...
```

## Opties

### Profiel (`--profile`)

| Profiel | Wanneer | Snelheid 4K60 (RTX 4080) |
|---|---|---|
| `youtube-4k` | **Aanbevolen.** Uploaden naar YouTube; NVIDIA nodig. H.264 High, 60 Mbit/s (max 68) | ~1x realtime |
| `nnvgpu` | Snel, NVIDIA, maar maar 25 Mbit/s: zichtbaar zachter (gras, bladeren) | ~1x realtime |
| (geen) | Zonder NVIDIA-kaart; draait op de processor | veel trager |

Eigen profielen kunnen in `~/.gopro-graphics/ffmpeg-profiles.json`, zie [bin/README.md](bin/README.md).
Video in 24–30 fps? YouTube raadt dan 35–45 Mbit/s aan: kopieer `youtube-4k` en verlaag `-b:v`/`-maxrate:v`.

### Overige keuzes

| Optie | Waarde hier | Betekenis |
|---|---|---|
| `--overlay-size` | `3840x2160` | Videoresolutie; kiest ook automatisch de layout `default-3840x2160` |
| `--units-speed` / `--units-distance` | `kph` / `km` | Eenheden |
| `--font` | `arial.ttf` | Lettertype |
| `--low-priority` | | Pc blijft bruikbaar tijdens het renderen |
| `--speed 2` | | Start met een snelheidslimiet (x realtime) |
| `--chunk-minutes` | `10` | Lengte van een stuk; bij stoppen gaat hooguit één stuk verloren |
| `--range 1:00:00 1:10:00` | | Alleen dit deel renderen |
| `--layout-xml mijn.xml` met `--layout xml` | | Eigen layout |
| `--map-style` | `osm` | Kaartstijl, zie [maps](maps/README.md) |
| `--privacy lat,lon,km` | | Kaart verbergen rond bijvoorbeeld je huis |

### De layout aanpassen

De 4K-layout staat in `gopro_overlay/layouts/default-3840x2160.xml`. Wat er nu in zit:

- linksboven: datum/tijd en snelheid, wit en half doorzichtig, zonder rand
- linksonder: wijk (alleen als die bekend is), straat, buurt, plaats, provincie; de labels iets lichter dan de waarden
- rechtsboven: kaart zonder rand, met zachte randen die in het beeld overlopen
- uitgeschakeld (staan als commentaar in het bestand, terug te zetten): hoogte/helling met grafiek,
  temperatuur, cadans, hartslag, GPS-info en de totale route (journey map / cairo)

Na een wijziging: eerst een snapshot (stap 4), dan pas de volledige render.

## Wat er nog openstaat

- **Totale route-kaart**: uitgeschakeld, moet nog opnieuw ontworpen worden.
- **Klok na de eerste clip**: omdat pauzes tussen clips wegvallen, loopt de klok na clip 1 niet meer gelijk
  met de echte tijd van die dag (de data zelf loopt wel gelijk met het beeld).
- **Wijk (district)** is vaak leeg: OpenStreetMap heeft voor Lelystad geen wijken. Wordt dan niet getoond.
- **1080p-layout**: het locatieblok valt onder uit beeld.
- **`gopro-dashboard.py` met `nnvgpu` op 4K** geeft een groene balk onderin (3840x2176); `gopro-render.py`
  heeft dat probleem niet.
- **Docker-image `gopro-dev-final`** (nodig voor stap 3) – hoe je die bouwt is nog niet beschreven.
- **Beeldtests**: een deel van de tests in `tests/layout` en `tests/widgets` faalt (verschillen in Pillow-versie),
  en opent bij elke fout een venster. Draai ze niet tijdens een render: honderden vensters vullen het
  videogeheugen en laten de GPU-render crashen.
- **Stap 1–3 in één keer**: nu nog drie losse handelingen; kan één script worden.
