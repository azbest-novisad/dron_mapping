# Drone Annotation Workspace v3.3

Iz korena projekta pokrenite sledeću PowerShell komandu. Potrebni su Python sa instaliranim projektom i FFmpeg na PATH-u. Zamenite putanje svojim lokalnim ulazima i otvorite adresu koju server ispiše, podrazumevano `http://127.0.0.1:8766/`.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --workspace --manifest "outputs\private\telemetry_manifest.json" --video "H:\AZBEST\flight.mp4" --objects "H:\AZBEST\buildings.geojson"
```

Ime MP4 fajla mora da se podudara sa poljem `source_filename` ako je navedeno u manifestu. `--objects` se može ponoviti za više lokalnih slojeva. GeoJSON koristi WGS 84 ako CRS nije naveden. Za drugi CRS koristite `--objects-crs`. Ako pored manifesta postoji `sync_report.json`, server ga učitava automatski.

### Guided Roof Mapping v1

Otvorite **Help / How to map roofs**. Vodič označava trenutni korak i ima prečice do odgovarajućih kontrola.

1. Izaberite kadar pomoću timeline-a ili dugmadi **Previous** i **Next**.
2. Kliknite **New outline**, obeležite najmanje tri ugla, proverite **Material** i kliknite **Save**. Za postojeću sačuvanu konturu koristite listu **Outline**.
3. Izaberite OSM, ručni ili uvezeni GIS objekat i proverite puni **GIS ID** pored mape. Unesite operatera u **Roof annotations** i kliknite **Link annotation to object**, **Create inventory object and link** ili **Change link**, prema prikazanoj akciji. Sam izbor GIS objekta samo menja prikaz. Ako zgrada nema GIS zapis, **Create new building** otvara postojeći ručni editor. Sačuvajte GIS zapis, pa potvrdite vezu. Za već izabran GIS zapis bez kanonskog objekta, isto dugme vodi do akcije **Create inventory object and link**.
4. U **Mapped roofs** pregledajte krovne sekcije i broj različitih kadrova. Izaberite postojeću sekciju. Za drugi fizički krov na istoj zgradi unesite naziv nove sekcije.
5. Unesite operatera u **Mapped roofs**, kliknite **Add to existing roof** ili **Add new roof section to selected building** i potvrdite. Na sledećem kadru ponovite korake 1–3 i izaberite istu sekciju ako vidite isti krov. Sekcija prihvata jednu anotaciju po snimku i vremenu kadra. **Change roof link** i **Unlink roof evidence** menjaju vezu uz audit zapis. **Open frame** otvara kadar iz trenutno učitanog snimka.

**Full identifiers** prikazuje redni broj anotacije u kadru (npr. `#01`), UUID anotacije, kanonski InventoryObject UUID, RoofSection UUID i izvorni GIS ID kada postoje. Jedna zgrada može imati više krovnih sekcija, a jedna sekcija više kadrova. Za snimke istog leta možete zadati isti `--flight-id`. Panel razlikuje broj kadrova, dodeljene letove i snimke bez identifikatora leta.

Za vežbu pokrenite isti interfejs sa sintetičkim video snimkom i GIS poligonom. Svako pokretanje pravi zasebnu privremenu SQLite bazu, koja se briše pri urednom gašenju.

```powershell
Remove-Item Env:PROJ_LIB, Env:PROJ_DATA, Env:GDAL_DATA -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --roof-demo --port 0
```

Otvorite ispisanu adresu. Ucrtajte veći pravougaonik u oba kadra i povežite obe anotacije sa istom sekcijom. Ucrtajte manji pravougaonik u drugom kadru i kreirajte drugu sekciju pod istim objektom. Proverite da sekcije prikazuju dva i jedan kadar. Ranije potvrđene GIS veze bez krovne sekcije ostaju vidljive uz objekat i zahtevaju izbor sekcije. Za kadar iz drugog snimka otvorite taj snimak zasebno.

Migracija dodaje `roof_frame_links_v1` i `roof_recording_flights`. Pre otvaranja postojeće baze sa novom šemom Workspace pravi privatni SQLite backup i proverava `PRAGMA integrity_check`. Postojeći poligoni, GIS reference, inventarski UUID-jevi i audit istorija ostaju dostupni. Povezivanje upisuje privatnu referencu na kadar i događaj u audit bez promene geometrije ili statusa objave.

### Provera videa, GIS-a i povezivanja

Nova kontura ima početnu procenu **Visually suspected fibre cement**. Pre čuvanja možete izabrati **Unknown** ili **Other**. Početna procena važi za novu konturu i nema uticaja na verifikaciju dokaza ili objavu.

- **No GIS link** označava konturu bez sačuvane GIS veze ili predloga.
- **Selected GIS object (not yet linked)** označava objekat izabran na mapi za moguću vezu. Sam klik ne upisuje vezu na konturu.
- **Suggested candidate (not confirmed)** označava predlog za konturu. Dugme **Suggest selected GIS object** priprema predlog, a **Save** ga upisuje kao nepotvrđen.
- **Linked GIS object** označava sačuvanu potvrđenu GIS vezu. Ako izaberete drugi objekat na mapi, prikazaće se i novi izbor dok je prethodna veza i dalje sačuvana.

### Operator workflow v1 extension

Use a test workspace directory and a synthetic video and GIS layer to exercise changes without writing to the production database. The isolated Chromium test in `tests/test_annotation_workspace.py` creates these fixtures automatically.

For a manual run, launch from an empty temporary working directory so the CLI creates its relative `outputs/annotation_workspace` there. Start in the project root and substitute absolute paths to test media:

```powershell
$workspacePython = (Resolve-Path .\.venv\Scripts\python.exe).Path
$operatorTestDirectory = Join-Path $env:TEMP ("azbest-operator-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $operatorTestDirectory | Out-Null
Push-Location $operatorTestDirectory
try {
  & $workspacePython -m drone_mapping.camera_gis_preview --workspace --manifest "C:\test\manifest.json" --video "C:\test\clip.mp4" --objects "C:\test\buildings.geojson"
} finally {
  Pop-Location
}
```

1. Draw and save two roof polygons in the same frame. Verify the material default on each new outline and override one before saving. Select one outline, choose a GIS object and save a proposal. Check the full source ID and status, then confirm the link. Click another map object and check that the confirmed and selected objects appear separately. Switch outline or frame and check that the map selection clears. **Full identifiers** includes **Copy identifiers**.
2. Resize the browser. On desktop, **Previous** and **Next** sit beside the timeline above the canvas. On a narrow screen, they stack above it. The annotation legend follows the canvas. Canvas outlines without a saved confirmed GIS link are dashed.
3. Link both outlines in one frame to the same canonical object, then link a third in another frame. The map badge should go from **1** to **2**. Click the object and follow **Roof sections and linked annotations** to inspect the object, roof section and annotation IDs. **GE**, **M**, and **E** denote Google Earth, manual GIS, and verified evidence. Frame count and assigned flight count are separate.
4. In **Play or seek video**, pause between annotation times, enter creator and reason, and click **Mark frame**. The optional note appears with the mark. Click a timeline mark to seek to its playback timestamp. Delete a mark with **Delete mark** and restore it with **Undo deletion**, including after restarting. A mark records a review candidate independently of annotation autosave and inventory.
5. Enter a full or unique leading Google Earth ID under **Find by GIS ID** and press Enter. On the production database, the example prefix `earth:a7ab09b3-827b-44e4-9a1c` matched the active record `earth:a7ab09b3-827b-44e4-9a1c-e253ca4ab7e5` in a read-only query. Use a synthetic feature to test writes. **Edit selected Google Earth record** saves a new working revision for name, description, and point longitude/latitude. Line and polygon edits currently cover name and description. In **Import history and recovery**, use **Preview deactivation of selected record**, review dependencies, enter the operator, and confirm. Use **Preview restore** for a singly deactivated feature. Annotations, associated sources, evidence and roof-section frame links can block deactivation. Use the batch controls only for a batch operation.

The `frame_bookmarks` migration adds a private table keyed by `(recording_id, id)`, indexed by recording and millisecond timestamp. It stores the optional flight ID, creator, reason, note, creation time and deletion time. Deletion is reversible and the most recent deletion is available after restart. The existing SQLite online backup and integrity check run before upgrading an existing workspace. Google Earth edits use existing revision and audit tables. The imported attributes, original geometry, normalized source geometry, raw import and batch records remain available. The original source geometry still drives import matching.

### Camera Compass & GIS Orientation

U lokalnom letu DJI_0858, CSV sadrži `OSD.yaw` za letelicu i `GIMBAL.yaw/pitch/roll` za gimbal. U četiri proverena uzorka iz manifesta gimbal pitch je −27,7°, roll je približno −90°, a yaw gimbala je blizu yaw-a letelice. Manifest označava sinhronizaciju kao provizornu i konvenciju uglova kao neproverenu. SRT ne daje orijentaciju kamere. U MP4 je FFprobe prijavio display matrix sa rotacijom 90° suprotno kazaljci na satu. Rotacija prikaza je proverljiva iz MP4 metapodataka. Yaw letelice ostaje zaseban podatak, a procena smera kamere je eksperimentalna. Nedostaju potvrđen geografski referentni okvir gimbala, kalibracija kamere u odnosu na gimbal i nezavisna provera vremena i smera za konkretan kadar.

- U editoru se JPEG dekodira u originalne piksele bez automatske rotacije. Početni prikaz koristi MP4 rotaciju u smeru kazaljke na satu ili postojeći podrazumevani ugao od 270° kad rotacija nije navedena. Dugmad rotiraju prikaz za 90°. Koordinate anotacije ostaju u originalnim pikselima.
- Za eksperimentalnu projekciju, `ψ` je gimbal yaw u smeru kazaljke od pretpostavljenog geografskog severa, `θ` je pitch sa negativnim nagibom naniže, a `ρ` roll u smeru kazaljke oko optičke ose. U koordinatama slike `x = −sin(ψ)`, `y = sin(θ) × cos(ψ)`. Ugao strelice od vrha slike je `wrap360(atan2(x, −y) × 180/π − ρ + R)`, gde je `R` prikazana rotacija JPEG-a (početna rotacija plus korisnički koraci). Ovo je projekcija pravca na ravninu slike oko optičke ose. Bez sva tri ugla, uz rotaciju van koraka od 90°, ili ako je dužina projekcije manja od 0,05, prikaz je **North unavailable**. Očitavanja koriste uzorak izabranog vremena manifesta. Postojeći sinhronizator interpolira uglove najkraćim lukom.
- Mapa počinje sa severom gore. **Align to camera** traži potvrdu i rotira GIS prikaz za `−wrap360(ψ)` oko centra prikaza. **North up** vraća rotaciju na 0°. Raster, geometrije, putanja i prostorni markeri koriste istu transformaciju. Oznake ostaju uspravne. Poravnanje je ručno i ostaje na izabranom uglu tokom premotavanja. Kod GIS uređivanja, inverzna transformacija vraća klik iz ekrana u koordinate mape pre preračunavanja u geografsku dužinu i širinu.

Za ručnu proveru otvorite snimak sa usklađenim manifestom i georeferenciranom podlogom. Menjajte kadar i rotirajte snimak u četiri položaja. Proverite oznaku **Experimental** ili **North unavailable**. Izaberite zgradu, potvrdite **Align to camera** i proverite da selekcija i GIS ID ostaju isti. Probajte zum oko kursora, pomeranje mape, **Fit selected** i pomeranje temena u probnoj bazi. Na kraju kliknite **North up**. U uskom prozoru proverite vidljivost kompasa i oba dugmeta.

### Adjacent near-duplicate recommendations

Read-only audit of DJI_0858 and the matching local telemetry export:

| Source | Available fields and limits |
| --- | --- |
| Extracted DJI SRT | 38 timed captions with GPS, distance, relative height, horizontal and vertical speed, aperture, shutter, ISO, EV and `DZOOM`. All 38 `DZOOM` entries were **1.000×**. No aircraft or gimbal attitude fields appeared in these captions. |
| Flight CSV | Aircraft latitude, longitude, height, altitude, XYZ/horizontal speed and yaw/pitch/roll. Gimbal yaw/pitch/roll are populated. No zoom or focal-length column appeared in this export. |
| MP4 metadata via FFprobe | 38-second H.264 video at 1920×1080 and 30000/1001 fps, a DJI subtitle stream and a DJI.Meta data stream. Container tags include creation time and a location. FFprobe did not expose per-frame zoom or motion from the proprietary DJI.Meta stream. |

For an optional offline pass, compare adjacent candidates within a short time window. Require synchronized valid aircraft position/height and attitude, stable gimbal angles with wraparound handled, and high similarity between bounded-size decoded images. If motion telemetry is missing or the alignment is unreliable, leave the pair unclassified. Calibrate thresholds against independently reviewed pairs. Treat observed zoom changes or markedly better sharpness, exposure and usable roof detail as reasons to offer that frame for review. Use image detail as its own signal when zoom is absent. Keep manually marked frames visible regardless of similarity. The output is an operator recommendation only. It never changes annotations, inventory links, material assessments or evidence. This pass is proposed here and does not run during editing.

On the Windows workstation, inherited PostgreSQL `PROJ_LIB` caused Rasterio/GDAL to open an incompatible PROJ database. Run the workspace or its tests from a PowerShell session with those overrides removed so the virtual environment uses its own data:

```powershell
Remove-Item Env:PROJ_LIB, Env:PROJ_DATA, Env:GDAL_DATA -ErrorAction SilentlyContinue
```

### Rad sa kadrovima i inventarom

1. Otvorite **Play or seek video** i premotajte video u plejeru. Telemetrija i editor biraju najbliže vreme iz manifesta. Timeline i dugmad **Previous** i **Next** iznad platna biraju precizne korake iz manifesta. Ako čuvanje anotacija ne uspe, proverite poruku i ponovite upis pre prelaska na drugi kadar.
2. Proverite brojeve **OSM / MANUAL / IMPORTED** i poruke pored mape. **Fit GIS objects** prikazuje uključene vektorske slojeve, **Fit flight** putanju, a **Fit selected** izabranu geometriju. Zumirajte i pomerite mapu pa kliknite poligon. GeoJSON slojevi sa različitim CRS-ovima mogu imati pojedinačni deklarisani CRS u svojim datotekama. `--objects-crs` primenjuje isti CRS na sve GeoJSON ulaze.
3. Izaberite sačuvan **Outline**, zatim GIS objekat. U delu za povezivanje proverite kanonski ID ili ponudu za kreiranje, unesite operatera i potvrdite vezu. Ako su prikazani drugi kanonski kandidati, proverite ih pre kreiranja zasebnog identiteta. **Change link** i **Unlink** beleže istoriju veze.
4. U **Import Google Earth file** izaberite lokalni KML/KMZ i kliknite **Preview import**. Proverite brojeve i prijavljene nevalidne zapise. Unesite operatera i kliknite **Confirm import**. Mapa i lista izvora osvežavaju se u istoj kartici.

**Selected annotation** koristi iste oznake `#01`, `#02` kao platno i lista poligona. **Full identifiers** prikazuje kopirljive identifikatore. Za promenu postojeće konture kliknite **Edit polygon**, pomerite teme i koristite **Undo**, **Redo**, **Save** ili **Cancel edit**. Ako upis ne odgovori za osam sekundi, kadar i lokalne izmene ostaju otvoreni. Ponovite upis ili proverite sačuvanu verziju ako je server možda primio prethodni zahtev.

**Video-linked** i **Verified evidence** su dodatni filteri nad izvorima. Broj kadrova i oznaka **E** mogu se pojaviti zajedno. Mapa po kanonskom objektu prikazuje jednu geometriju od trenutno uključenih izvora. Prednost imaju ručni otisak, OSM otisak, uvezeni poligon, pa uvezena linija ili tačka. Ostali izvori dostupni su u detaljima inventarskih veza. Filteri menjaju samo prikaz.

### Arhiviranje i oporavak GIS zapisa

U **Import history and recovery** izaberite batch po nazivu izvora, vremenu, broju zapisa i punom ID-ju. **Preview undo** pokazuje tačne zapise i zavisnosti pre potvrde. **Preview deactivation of selected record** radi istu proveru za odabrani ručni ili uvezeni izvor. Upišite operatera i potvrdite tek posle pregleda. **Preview restore** vraća pojedinačni arhivirani zapis, a **Preview restore batch** vraća zapise arhivirane zajedno iz tog batch-a.

Aktivne video-veze, drugi aktivni izvori, dokazi i naknadne revizije mogu blokirati poništavanje. Ispravite ili raskinite video-vezu u njenom kadru, ili evidentirajte pregledanu korekciju kao novu reviziju izvora. Batch koji je menjao postojeći zapis zahteva zasebnu korekciju. Oporavak menja vidljivost izvora, uz očuvanje originalnog uvoza, UUID-a i istorije.

Migracija `gis_recovery_v1` dodaje tabele za batch-eve, njihove revizije i arhivirane izvore. Baza se kopira SQLite backup mehanizmom pre migracije i kopija prolazi `PRAGMA integrity_check`.

Kada browser prijavi problem sa dekodiranjem, napravite lokalnu kompatibilnu kopiju uz isti vremenski raspored i prosledite je preko `--preview-video`. `--video` i dalje bira original za izvlačenje kadrova i identitet postojećih anotacija.

```powershell
ffmpeg -n -i "H:\AZBEST\DJI_0858 r potok.MP4" -map 0:v:0 -an -c:v libx264 -pix_fmt yuv420p -fps_mode passthrough -movflags +faststart "outputs\private\dji_preview.mp4"
```

## Lokalni ortofoto i GIS slojevi

Iz korena projekta instalirajte dodatak za raster. Ako promenljive `PROJ_LIB` ili `PROJ_DATA` upućuju na nekompatibilnu instalaciju PROJ-a, na primer onu iz PostGIS-a, uklonite ih iz trenutne PowerShell sesije pre pokretanja pregleda.

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[orthophoto]'
# Samo ako Rasterio prijavi nekompatibilan proj.db:
Remove-Item Env:PROJ_LIB, Env:PROJ_DATA -ErrorAction SilentlyContinue
```

- **GeoTIFF** (`.tif` ili `.tiff`). Dovoljan je `--basemap "H:\AZBEST\ortofoto.tif"`. Potrebni su ugrađeni geografski ili projektovani CRS i afina transformacija koja povezuje piksele sa tim CRS-om. Za velike rastere koristite interno popločan GeoTIFF sa internim pregledima.
- **PNG/JPEG sa world file-om.** Dodajte `--basemap "H:\AZBEST\ortofoto.png" --basemap-world-file "H:\AZBEST\ortofoto.pgw" --basemap-crs EPSG:32634`. World file ima šest redova sa decimalnom tačkom, redom A, D, B, E, C, F. C i F su koordinate centra gornjeg levog piksela. Navedite stvarni CRS, a ne CRS GeoJSON sloja po automatizmu.
- **PNG/JPEG sa eksplicitnim granicama.** Za nezakrenut raster sa severom gore dodajte `--basemap "H:\AZBEST\ortofoto.png" --basemap-crs OGC:CRS84 --basemap-bounds WEST SOUTH EAST NORTH` i zamenite oznake stvarnim spoljnim granicama piksela u decimalnim stepenima. Prihvaćen je i `EPSG:4326` uz isti redosled koordinata.

Podržane su 8-bitne slike u sivim tonovima, indeksiranoj paleti ili RGB/RGBA, sa geografskim obuhvatom bez prelaska antimeridijana. Server reprojektuje lokalnu sliku u WGS 84 i šalje samo tražene PNG pločice do 256 × 256 piksela. Nivo prikaza zavisi od zumiranja i izvorne rezolucije. Pregled radi na loopback adresi, bez mrežnih podloga. Izvorne rastere, GPS i OSM GeoJSON čuvajte u `H:\AZBEST` ili `outputs/private`.

U desnom panelu točkić zumira oko pokazivača, dugmad **+** i **−** oko centra, a prevlačenje pomera mapu. Najveće uvećanje prikazuje oko pola metra širine terena. **Fit all** obuhvata sve učitane podatke, **Fit flight** GPS tačke, a **Fit selected building** izabrani otisak. **Reset** vraća početni obuhvat i uključuje slojeve. Prekidači **Orthophoto**, **Buildings**, **Flight path** i **Camera direction** rade nezavisno. GPS oznake položaja ostaju vidljive kad se putanja sakrije. Bez ortofota mapa prikazuje dostupne vektorske slojeve.

Selektabilni otisci dolaze iz lokalnog OSM GeoJSON sloja (`Polygon` ili `MultiPolygon`). Prikazuju se izvorni `Feature.id` i postojeći GIS ID koji koriste anotacije. Za postojeće veze zadržite ime GeoJSON datoteke i izvorne identifikatore.

### Pilot Rokov potok

- Koristite `outputs/private/rokov_potok_0858_1s/telemetry_manifest.json` i originalni MP4 `DJI_0858 r potok.MP4` naveden u manifestu. Susedni `sync_report.json` učitava se automatski. U komandi prilagodite putanju do MP4 ako je na drugom disku.
- Za povezivanje pripremite lokalni GeoJSON `FeatureCollection` koji sadrži stvarne otiske zgrada za područje pilota kao `Polygon` ili `MultiPolygon`. Prstenovi moraju biti zatvoreni. Koristite stabilne `Feature.id` i zadržite ime sloja između sesija. Podrazumevane koordinate su longitude/latitude u WGS 84. Ako je GeoJSON zaista u drugom CRS-u, navedite njegov stvarni CRS sa `--objects-crs`.
- Za podlogu pripremite lokalni GeoTIFF koji pokriva područje pilota i sadrži CRS i afinu transformaciju.

Komanda za pilot sa primerima putanja. Prilagodite ih rasporedu svojih lokalnih datoteka.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --workspace `
  --manifest "outputs\private\rokov_potok_0858_1s\telemetry_manifest.json" `
  --video "H:\AZBEST\DJI_0858 r potok.MP4" `
  --objects "H:\AZBEST\rokov_potok_buildings.geojson" `
  --basemap "H:\AZBEST\rokov_potok_ortofoto.tif"
```

Za proveru samog kadra pokrenite komandu sa `--workspace`, `--manifest` i `--video`. Poruke o nedostajućem rasteru i GeoJSON sloju tada su očekivane.

## Uvoz Google Earth inventara

Pokrenite pregled iz korena projekta. Koristite privatnu lokalnu kopiju izvornog KML-a ili KMZ-a. Opcioni `--objects` učitava OSM sloj za predloge duplikata. Ručne geometrije i ranije uvezeni zapisi čitaju se iz iste baze koju koristi `--workspace`.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.inventory_sources "outputs\private\Azbest.kml"
```

Pregled ispisuje broj tačaka, linija i poligona, nevalidne zapise po rednom broju Placemark-a i moguće duplikate. Broj geometrija unutar MultiGeometry može biti veći od broja Placemark-a. Predlozi se zasnivaju na preseku učitanih geometrija. Za mrežne reference iz KML-a potreban je lokalno sačuvan izvor sa samim Placemark zapisima.

Posle pregleda prosledite isti ulaz i token iz polja `token` uz oznaku operatera. Iste opcije `--source-key`, `--objects` i `--update` koristite pri pregledu i potvrdi.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.inventory_sources "outputs\private\Azbest.kml" --operator "Operater" --apply "<token>"
```

Ponovljeni import istog sadržaja je idempotentan. Za novu verziju izvora dodajte `--update` i ponovite pregled. Podrazumevani ključ izvora je ime datoteke bez obzira na velika i mala slova. Za različite izvore sa istim imenom, ili za izvor koji će se preimenovati ili promeniti format, koristite stalan `--source-key` od prvog pregleda. Placemark bez ID-ja se uparuje preko dokumenta, fascikle, naziva i geometrije. Dvosmislene izmene traže sređivanje izvornog dokumenta. Zapisi koji nedostaju u novoj verziji ostaju dostupni radi postojećih veza. Posle potvrde osvežite stranicu workspace-a.

U GIS panelu uključite **OSM**, **MANUAL** ili **IMPORTED** za prikaz slojeva. Odaberite uvezeni zapis na mapi ili iz liste **Google Earth record**, pa otvorite **Inventory associations**. Izaberite kandidata ili upotrebite **Associate another source** i odaberite drugi objekat sa mape. Unesite operatera i sačuvajte asocijaciju. Dugme za povezanu OSM ili ručnu geometriju bira taj poligon za sledeću vezu sa krovom i zadržava Google Earth zapis kao izvornu referencu. **Propose map selection** ili **Confirm GIS link** primenjuje izbor na video-anotaciju. Uvezeni zapis nosi oznaku `unreviewed` ili `invalid`. Nazivi i opisi iz izvora ostaju evidencija iz izvornog dokumenta.

Migracija pri otvaranju privatne baze dodaje `earth_sources`, `earth_object_revisions`, `inventory_members` i `inventory_link_audit`. Čuva izvorne bajtove svake prihvaćene verzije i koristi postojeće tabele anotacija i revizija za video-veze. Sistem čuva sve u `outputs/annotation_workspace/annotations.sqlite3`. KML/KMZ ulaze i rezervne kopije držite u privatnom direktorijumu.

Čitač prihvata lokalne KML 2.2 dokumente do 32 MiB, do 10.000 Placemark-a i KMZ sa do 256 članova i 64 MiB deklarisanog ukupnog raspakovanog sadržaja. Ograničen je i odnos kompresije po članu. Arhiva se čita u memoriji. Prikaz i poređenje koriste 2D longitude/latitude; izvorne visine i XML ostaju u bazi. Pregled kandidata koristi do 20 prostorno presečenih zapisa po indeksu. Ako su oba izvora već u različitim kanonskim grupama, upis prijavljuje konflikt.

## Kanonski inventar i interni izvoz

Workspace koristi postojeću privatnu bazu i tabelu `inventory_members` kao jedinu trenutnu vezu izvornog i kanonskog identiteta. Migracija `national_inventory_v1` dopunjuje postojeće kanonske ID-jeve zapisima objekata, a ručne i Google Earth zapise indeksira uz reference na njihove izvorne revizije. OSM koristi postojeći GIS sažetak i izvorni Feature ID. Sirovi OSM atributi iz lokalnog sloja čuvaju se privatno kada se izvor upotrebi u inventaru. Postojeći kadrovi i GIS revizije ostaju izvorne tabele. Pri prvom otvaranju postojeće baze SQLite backup sa proverom integriteta ide u privatni poddirektorijum `backups`. Greška pri backup-u prekida migraciju.

Interna Python klasa `drone_mapping.national_inventory.Inventory` radi nad postojećim `WorkspaceStorage`. Operater koristi `create`, `attach`, `detach` i `attach_drone_annotation` za eksplicitne izvore, `review_queue` za predloge i `sections` za krovne celine. `merge` zadržava oba UUID-a i usmerava spojeni identitet na aktivni. `rollback_merge` vraća veze ako su one i dalje u očekivanom stanju. Krovne celine, dokazi i izvorne reference zadržavaju prvobitnog vlasnika, pa se mogu jednoznačno prikazati nakon poništavanja.

Dokaze dodajte sa `evidence`. Dokumenti i fotografije upisuju lokalnu putanju i SHA-256, pa se fajlovi čuvaju u privatnom prostoru poput `data/private`. Za nalaz prvo pregledajte i prihvatite laboratorijski izveštaj sa `review_evidence`, pa evidentirajte uzorak i njegov nalaz sa `lab_sample`. Status materijala važi za krovnu celinu. `not_detected_in_sample` opisuje rezultat uzorka. Evidentiranje laboratorijskog nalaza, prihvatanje dokaza, moderacija prijave i odobrenje objave imaju odvojene zapise u auditu.

Građanske prijave ostaju privatne i odvojene od kanonskih zapisa. Lokalni pozivalac prosleđuje listu ovlašćenih identiteta u `Inventory(storage, moderators={...})` na osnovu poverljivog operativnog konteksta. Model proverava taj spisak i zabranu samoodobravanja. Za portal su potrebni stvarna autentifikacija, kontrola pristupa i bezbedan prijem priloga. U modelu postoje ograničenje brzine po identitetu, provera identičnog sadržaja, prijave zloupotrebe i istorija odluka.

`public_projection()` vraća interni JSON-kompatibilan pogled tek uz posebnu odluku `publication(..., "approved", ..., visible=True)`. Izvoz sadrži kanonski ID, tip objekta i status materijala po krovnoj celini. Izmenjen zapis traži ponovnu odluku o objavi. Precizne lokacije, slobodan tekst, kontakti, putanje i prilozi ostaju privatni. Workspace nema javne endpointe za prijave, moderaciju ili izvoz.

## Rad sa kadrom

### Lokalni GIS Object Editor

U režimu `--workspace`, **Select building** omogućava izbor uvezenog ili lokalnog objekta na mapi. Lista **Local object** obuhvata i zapise koji čekaju lociranje. Zadržite pokazivač nad identifikatorom ili nad poligonom za pun GIS ID i izvor.

Izaberite **Add building**, unesite operatera i tip objekta pa klikovima postavite temena. Povucite teme da ga pomerite ili prevucite mapu između temena. **Undo** i **Redo** vraćaju korake crtanja i pomeranja, **Save** zatvara i čuva poligon, a **Cancel** odbacuje nacrt. Za naknadnu izmenu izaberite objekat i kliknite **Edit local building**.

Bez georeferenciranog rastera poligon se čuva kao `approximate`. **Save location pending** čuva zapis bez koordinata. Za `orthophoto_traced` nacrtajte poligon unutar učitanog rastera. Za `independently_verified` upišite i izvor nezavisne provere. Oznaka opisuje poreklo i proveru geometrije koju je zabeležio operater.

Izaberite lokalni ili uvezeni objekat pre nego što upotrebite **Propose map selection** ili **Confirm GIS link** na anotaciji krova. Promena ili uklanjanje veze beleže prethodnu i novu referencu pri čuvanju anotacije. Položaj drona služi kao orijentir.

Lokalni objekti imaju `local:<UUID>` i čuvaju se sa istorijom u tabeli `gis_object_revisions`. Promene veza su u tabeli `gis_link_revisions` iste privatne SQLite baze. Izvorni GeoJSON ostaje netaknut.

Na širokom ekranu fotografija je levo, GIS mapa desno, a vremenska linija i lista anotacija su ispod njih. Klizač **Photo panel width** menja širinu fotografije. Na uskom ekranu paneli se prikazuju jedan ispod drugog. Upozorenje o sinhronizaciji je vidljivo iznad panela. Za GPS, orijentaciju i detalje izveštaja otvorite **Technical details**.

1. Izaberite kadar klizačem, dugmadima Previous i Next ili oznakom vremena na mapi.
2. Zumirajte točkićem oko pokazivača. Za pomeranje koristite **Pan**, srednji taster miša ili Shift i povlačenje. **Fit photo** prikazuje celu sliku, **1:1** prikazuje jedan piksel kadra po CSS pikselu, a **Reset view** vraća početni prikaz i isključuje režim pomeranja.
3. Prikaz počinje sa 90° suprotno od kazaljke na satu (oznaka 270°). Koristite **Rotate left**, **Rotate right** i **Reset rotation**. Reset vraća 270°. Smer prikaza ostaje izabran pri prelasku na sledeći kadar u istoj kartici. Položaji temena se čuvaju u originalnim pikselima.
4. Kliknite **New outline** da pređete iz pomeranja u crtanje, pa klikovima označite temena krova. **Save** zatvara, validira i trajno čuva konturu sa najmanje tri temena. Za pomeranje slike tokom crtanja držite Shift i povucite kadar. Poligon izaberite klikom ili iz liste **Outline**, kliknite **Edit polygon**, pa povucite teme. U režimu uređivanja isto dugme **Save** validira i čuva izmene postojeće anotacije. **Undo** i **Redo** vraćaju izmene, a **Delete selected** uklanja izabrani poligon iz trenutne verzije kadra.
5. Po potrebi izaberite materijal i status pregleda. Vizuelna procena vlaknocementa ne potvrđuje prisustvo azbesta.
6. Izaberite zgradu na mapi. Proverite istaknuti poligon i njegov GIS identifikator. Kliknite **Propose map selection** ako je veza nesigurna ili **Confirm GIS link** ako ste je proverili. Anotacija može ostati i bez veze. Bez GeoJSON sloja sa poligonima zgrada, crtanje i čuvanje ostaju dostupni.
7. Kliknite **Save** ili pređite na drugi kadar. Pri prelasku, editor sačeka potvrdu upisa svih izmena. Za otvorenu konturu sa najmanje tri temena nudi završavanje i čuvanje ili ostanak na istom kadru. Ako upis ne uspe, trenutni kadar i izmene ostaju u editoru. Dok je upis u toku, dodatni zahtevi za promenu kadra se preskaču.
8. Kliknite **Reload saved annotations** ili se vratite na isti kadar nakon ponovnog pokretanja servera. Ako druga kartica u međuvremenu sačuva kadar, upis će biti odbijen uz poruku o konfliktu. Ponovno učitavanje traži potvrdu pre odbacivanja lokalnih izmena.

## Lokalno skladište i identitet

SQLite baza se nalazi u `outputs/annotation_workspace/annotations.sqlite3`, unutar direktorijuma koji Git ignoriše. Čuvajte MP4, GeoJSON sa privatnim lokacijama, telemetriju i rezervne kopije u ignorisanim privatnim direktorijumima. Za kopiranje baze ugasite server. Sačuvane izmene preživljavaju restart. Otvorena kontura i nesačuvane izmene postoje u kartici do upisa. Pregledač upozorava pri napuštanju stranice kada ima nesačuvanih izmena.

Anotacija ima sopstveni identifikator. Snimak se identifikuje SHA-256 sažetkom sadržaja MP4, a kadar traženim vremenom u milisekundama. Upis čuva i originalnu rezoluciju, položaje temena, vreme poslednje izmene i poreklo `local_operator`. Potvrđene anotacije iste GIS zgrade dele njen `roof_id` kroz sve kadrove. Zadržite ime GeoJSON fajla i koristite stabilno GeoJSON polje `Feature.id`. Kada ono nedostaje, identitet zavisi i od geometrije.

Statusi `draft`, `submitted`, `approved` i `needs_changes` su lokalne oznake pregleda. Aplikacija nema korisničke naloge ni autentifikaciju. Drugi procesi i korisnici sa pristupom računaru mogu koristiti lokalni server dok radi. Prikaz koristi lokalni sloj i telemetriju. Vreme označava poziciju traženu od FFmpeg, dok sinhronizacija sa GPS-om ostaje okvirna.
