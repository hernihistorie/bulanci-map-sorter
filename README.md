# Bulánci map-sorter

This app is designed for sorting, creating screenshots, and adding metadata to fan-made maps for the game **Bulánci**.

The application is started by:

```bash
python main.py
```

The processing pipeline consists of the following steps:
* Hasher
* Name getter
* Screenshoter
* Creating HTML overview

---
## Map metadata structure
There is 13 metadata attributes describing the maps. Some of them are generated from the source files, some are attributed with external tool or manually.

### Automatically generated metadata
Some metadata are obtained from the orginall `.eap` file. Namelly:
- **guid**: Originall ID given to the map by the editor.
- **name**: Name visible in the menu of the game.
- **author_eap**: Author stored in a `.eap` file.
- **music**: Name of the sound file stored in `.eap` file.

### Description metadata
Metadata describing the contents of the map and context in which was map made, and which has assigned source from which this information was acquired.
- **year**: Year in which was map first distributed.
- **description**: Description given by the creator of the map. The description allways comes from the website or other place that is directly connected to the maker of the map.
- **description_source**: URL, PoO ID or other source from which the **year** and **description** attributes were taken. 
- **description_note**: Note giving additional context which is not apparent from the source alone. If the same note relates to more than one map, it is written just in one main `.json` file and in all other `.json` files is the **description_note** filled with the whole name of the main `.json` file.

### Visibility
- **privacy**: Some maps can be hidden because author asked for that. Maps are either *public* or *hidden*.
- **nsfw**: Some maps contains not safe for work content. Attribute is set as *false* if it is **safe for work**, and as *true* if it is **not safe for work**.

### Other metadata
- **author**: Author name assigned by the curator. This metadata may differ from the **author_eap** entry and represents the canonical form of the author's name. 
- **places_of_occurences**: A set of all the virtual places where the map was distributed. If the map was distributed on the website, it is a string of a shortened URL is used (`bulanci.cz` for instance), if the map was distributed on a cloud storage like UložTo or Webshare, it is a string made of the name of the cloud combined with URL slug (for example `UlozTo_sqdUsfss`).
- **duplicate_of**: Some maps have different guid and hash, but looks completely the same. The map, which is declared an original has this attribute missing, the one, which is declared as a copy has a string in form of the name of the original `.eap` file stripped of the file extension. 

### What is used where?
Some of the metadata is visible on the website, some of them are used for filtering the maps and some are here just for the curator.
#### Visible on the website
- **name**
- **year**
- **description**
- **author**
- **music**
- **places_of_occurrences**
#### Used for filtering what is present on website
- **duplicate_of**: If it is filled, the file itself is not present on the website and metadata are merged with the "original".
- **privacy**: If the map is *hidden* than the both metadata and `.eap` file is not shown on the website.
- **nsfw**: *I dunno, hidden screenshots IG????*
#### Only for curators
- **guid**
- **description_source**
- **description_note**
- **author_eap**
---
## Author metadata structure
There is a YAML file with all the people and clans, that created maps or websites. This yaml uses severall attributes:
- **alias**: Alias of the author
  - **visible**: Is the alias shown??
- **web**: Shortened URL of a website created or co-created by the author, as used as a key in `web_metadata.yaml`.
- **description_cs**: Description of the author in czech.
- **description_en**: Description of the author in english.
- **clan**: If the described entity is a clan, the attribute is boolean **true**. If the entity is a part o a clan, than the attribute is a string with the name of the clan.

---
## Hasher

This part sorts `.eap` files from the `unsorted_maps` folder by creating hashes of the files and checking whether a file has already been processed.

* If the file has already been sorted, the script increases the occurrence counter for the existing map.
* If the file is new, it is moved to the `_MAPS_` folder and a `.json` file with metadata for this map is created.

---

## Name getter

This script semi-automatically retrieves the name of the map.

Due to the compression of `.eap` files, it is too difficult to extract the map name directly from the binary data. Instead, the name is obtained from a screenshot of the game menu using OCR.

For this script to work correctly, you must grant permission to access the mouse and display. The easiest way to do this is:

```bash
xhost +
```

The extracted name is then added to the corresponding `.json` metadata file.

---

## Screenshoter

This script creates a screenshot of the map and its loading screen.

Like the Name getter, this script requires permission to access the display and mouse. The easiest way to allow this is:

```bash
xhost +
```

The resulting images are saved as `.png` files in the `maps_images` folder.

---

## Create HTML maps overview

This script generates an HTML table from all `.json` metadata files. The table contains selected metadata and preview images of the maps.

The generated HTML file must be opened in a web browser for browsing.

---

## Map files and deployment

The `.eap` files in `_MAPS_` aren't in git. They live on coruscant (the NAS), and the website (haweb) serves them from there through hhbox. `maps_files.json` describes them for the website: for every file in `_MAPS_`, its size and its CRC32, MD5, SHA-1, SHA-256 and BLAKE3.

```bash
uv run python maps_files.py                    # regenerate maps_files.json after changing _MAPS_
uv run python maps_files.py --check DIR        # check a copy of the maps against maps_files.json
uv run python maps_files.py --check DIR --sizes-only
uv run python deploy_maps.py --dry-run         # what would be uploaded to coruscant
uv run python deploy_maps.py                   # upload to coruscant and verify
```

`deploy_maps.py` uploads only if `_MAPS_` matches `maps_files.json`. It sends the files with rsync over SSH as you to `~/bulanci-maps-upload/` on `nas.herniarchiv.cz`, then uses `sudo` (which may ask for your password) to copy them to their place, read-only for everyone else, and check every file's SHA-256 there. Only changed files are sent, so later uploads are quick. If the check fails, run it again with `--checksum` to compare file contents instead of sizes and times.

---

## Web screenshoter

`screenshot_webs.py` takes an 800×600 screenshot of every website in `web_metadata.yaml` and saves it to `web_images/{id}.png`.

```bash
uv run playwright install chromium   # first time only
uv run python screenshot_webs.py            # sites without a screenshot yet
uv run python screenshot_webs.py 2 14       # re-take specific ids
uv run python screenshot_webs.py --force    # re-take everything
```

The page is rendered from the `canon_url` capture without the Wayback Machine toolbar: the browser opens the *original* URL and every request is redirected to the raw (`id_`) archived copy from the same date, so nothing is loaded from today's web. Flash is rendered with [Ruffle](https://ruffle.rs/). Files missing from the archive stay missing (broken images, empty Flash boxes).

Requests to the Wayback Machine identify themselves as `Czechoslovak Game Archive Bot (herniarchiv.cz, info@herniarchiv.cz)`. The Wayback Machine temporarily refuses connections from clients that make too many requests, so the script is deliberately slow and caches all archive responses in `.wayback_cache/` (re-taking screenshots is then fast).

If an automatic screenshot is not good enough (Flash that Ruffle can't handle, content missing from the archive, …), save a hand-made one as `web_images/{id}_manual.png`. It takes precedence over the automatic one and the script won't touch that site anymore; `web_image_path(id)` returns the right file.
