# Distant Life

## 🍿 Video Demo

https://youtu.be/zrIuFmyARn8

<br/>

![Distant Life](./static/logos/logo-light-blue.svg)


## 🤖 Description

Raise virtual pets while improving your language skills! You've landed on a new planet and need to learn words and phrases in order to grow your family of pets and travel to new worlds. Certain pets can only be adopted with enough experience, and quizzes for certain words and phrases can only be unlocked once you've adopted the pets that live on the corresponding planet. 

In addition to growing your pets, you'll be able to review words and test your knowledge with short quizzes. Gain experience as you answer quiz questions correctly. 

Future enhancements include:

- Generate vocabulary automatically from quest stories (admin tool)
- Duplicate vocabulary detection and merge workflow
- Vocabulary review and approval workflow with draft state
- Tracking which words are learned
- Notifications
- Badges earned
- Stores and inventory where a user can practice purchasing and using items in their targeted learning language
- Customized pets (colors)
- Customizable avatars
- Location backgrounds for different areas
- Setup local environment to support compiling css based on [custom scss](https://github.com/virtual/fed-projects/tree/main/source/_assets/sass/04)
- Autogenerate flash cards and quizzes based on the vocabulary in each set

#### Building the SCSS

This project uses Dart Sass to compile SCSS to `static/styles.css`, and the SCSS sources live in `source/sass/` driven by `source/sass/styles.scss`.

- Use Sass variables for build-time logic: breakpoints, fixed sizes, color calculations, and generated classes.
- Use CSS custom properties for runtime theming: colors, surfaces, accents, and values you might want to override per page, mode, or user setting.

```bash
npm install # install dev dependency (one-time)
npm run build:css # build CSS once
npm run build:css:prod # build production CSS (minified, no source map)
npm run watch:css # or run a watcher in development
```

### 📔 Administration

The admin dashboard (available at `/admin/` for users with admin role) provides comprehensive vocabulary and set management using the canonical lemma-based schema:

#### Vocabulary Import Workflow

Use `scripts/vocab_importer.py` to build and apply starter vocabulary imports:

```bash
python scripts/vocab_importer.py prepare --language he --limit 3000 --output starter_vocab_review.csv
python scripts/vocab_importer.py apply --input starter_vocab_review.csv --db distantlife.db --word-set-id 1
```

Recommended review file columns:

- `hebrew_primary`
- `hebrew_vocalized`
- `english`
- `pos`
- `relation_type`
- `source`
- `confidence`
- `review_status`
- `notes`

The importer keeps Hebrew as the primary lemma form, stores vocalized Hebrew as a non-primary form, and links English through `sense_translation`.

#### Admin Vocabulary Management

At `/admin/vocabulary/`, admins can:

- **Search & Filter**: Find vocabulary by lemma value with pagination (20/50/100 rows per page)
- **Create**: Add new vocabulary entries with language, part-of-speech, optional image path, and a duplicate check before save
- **Edit**: Modify existing primary form, vocalization, definition, Part of Speech (POS), and image paths
- **Bulk Actions**: Select multiple vocabulary items and publish or archive in batch
- **View Usage**: See how many word sets each vocabulary item appears in

Creating a lemma shows similar existing vocabulary as you type. Saving an exact
duplicate of an existing primary form in the same language is blocked unless the
admin explicitly chooses **Create anyway** for an intentional homonym.

#### Upload Vocabulary CSV

At `/admin/upload/`, admins can bulk-import vocabulary into word sets using CSV files. 

The uploader expects at least 5 columns in this exact order:

1. First language name (must match an entry in `languages.name`)
2. First language pronunciation
3. Second language name (must match an entry in `languages.name`)
4. Second language pronunciation
5. `word_type` (must match an entry in `word_type.type`, for example `noun`)

The first row must be headers. Header text is used to detect each column.

Required pattern:

```csv
<Language1>,<Language1Pronunciation>,<Language2>,<Language2Pronunciation>,word_type
```

How column direction works in the admin UI:

- The selected set gets the second language column.
- If you choose "Add first column to additional set", the first language column is added to that additional set.

Example: Upload to a Hebrew set (Translated language) with native language English:

```csv
English,en_pronunciation,עברית,he_pronunciation,word_type
dog,dawg,כלב,kelev,noun
cat,kat,חתול,chatul,noun
```

Optional extra columns are currently ignored by the importer, so you can include reference-only columns (for example a nikkud variant) without breaking upload.

#### Part of Speech (POS) Management

- Noun (שֵׁם עֶצֶם): A person, place, thing, or idea.
- Verb (פֹּעַל): An action or state of being.
- Adjective (שֵׁם תֹּאַר): A word that describes or modifies a noun.
- Adverb (תֹּאַר הַפֹּעַל): A word that modifies a verb, adjective, or another adverb (often ending in "-ly" in English).
- Pronoun (כִּנּוּי גּוּף): A word used in place of a noun (e.g., I, she, they).
- Preposition (מִילַת יַחַס): Describes the relationship between a noun and another part of the sentence (e.g., in, on, at, from).

POS values are stored in the `word_type` table and referenced by `lemma.pos_id` and `sense.part_of_speech`. The front end now resolves the display label from `word_type.type` for both new and existing vocabulary, so old entries and new imports use the same logic.

Canonical POS rows are:

| ID | `word_type.type` |
| --- | --- |
| 1 | `noun` |
| 2 | `adj` |
| 3 | `verb` |
| 4 | `adv` |
| 5 | `prep` |

Imports and admin forms accept common aliases (`adjective`, `adverb`,
`preposition`, ...) and normalize them to these short labels. `word_type.type`
is case-insensitively unique, and `lemma.pos_id` must agree with the lemma's
primary `sense.part_of_speech`; the database validation script checks both.
If a row has a POS ID with no matching label, the UI falls back to showing the
numeric ID instead of breaking.

### 🪐 Localization and Internationalization

To better support users, the site supports language translation and internationalization. For languages that require a right-to-left (RTL) reading direction, the interface mirrors the normal reading direction. In addition, RTL includes small enhancements such as flipping the active pet image and general site layout.

From their profile, a member can switch between their native language and their targeted learning language. Currently, Distant Life only supports English and Hebrew but has been developed to dynamically support more languages.

Word sets and quizzes are supported using a translation table in the SQLite database. Alternatively, front-end words (text keys) such as "Log in", "Complete", "Profile", etc are defined and translated using Babel translations. 

------

## File overview

The site is setup using Python, Flask with Jinja templates, and a custom CSS stylesheet.

Python files

- **application.py** - Contains routes and connection information for Redis (used for session storage) and the SQLite database connection (used for saving data.)
- **fileparser.py** - Processes the uploaded CSV used by admin to add words to word sets dynamically. Files are temporarily stored in `static/files` and then deleted after being processed to save space on the server.
- **helpers.py** - Contains reusable functions and decorators that are used within the application
- **wsgi.py** - Used for automatically running the virtual environment on an nginx server

Template files

- General Layout:
  - **global** - A directory of global includes for the header, footer, and sidebar. These items were refactored into global includes due to the multiple layouts necessary for logged-in versus the anonymous full-page view. Using the global includes allows for easier maintenance.
  - **layout-1col.html** - The general page layout with a sidebar.
  - **layout.html** - The general page layout but full-width.
  - **macros.html** - Contains reusable components for the Jinja templates: experience bar.
- User pages:
  - **about.html** - Displays information generally about the site and credits.
  - **adopt.html** - Allows a user to adopt a pet.
  - **apology.html** - The error page shows the error code and related message.
  - **dashboard.html** - The default landing page after logging in. Shows recent notifications and news items.
  - **index.html** - The front page (anonymous) for visiting users.
  - **list.html** - The list of a user's pets; also contains a link to adopt more.
  - **profile.html** - The user's profile settings for native language, target learning language, account information, and password reset.
  - **quizset.html** - The quiz module for testing ability to identify words and phrases.
  - **train.html** - The list of available word sets that a user can learn and test on.
  - **trainset.html** - The learning module for a word set.
- Sign up and login pages:
  - **login.html** - Allows a user to log in.
  - **signup.html** - Allows a new user to sign up.
- Admin pages (under `/admin/`):
  - **admin/index.html** - Admin dashboard with summaries of vocabulary, senses, and sets.
  - **admin/vocabulary.html** - List vocabulary with search, pagination, bulk action controls.
  - **admin/vocabulary_create.html** - Form to create new vocabulary items.
  - **admin/vocabulary_edit.html** - Form to edit vocabulary values, POS, and optional image paths.
  - **admin/upload.html** - CSV upload form for bulk-importing vocabulary into word sets.

Other files:

- **babel.cfg** - Sets up which files to scan for translation text keys.
- **messages.pot** - The full list of words that will be converted into translation keys (in the `translations/en/LC_MESSAGES` and `translations/he/LC_MESSAGES` folders.)

------

## Data structure

![database structure map](./static/readme/Distantlifedb.png)

### Database Schema

The lexical data structure uses a **lemma-based linguistic model** defined by `schema_current.sql` (the historical cutover migration is recorded in `migrations/001_big_bang_lemma_cutover.sql`). This supports richer linguistic relationships and better supports different word forms across languages.

#### Core Tables

- **lemma** - The base form of a word. Contains:
  - `language_id`: Language of the lemma
  - `pos_id`: Part-of-speech (noun, verb, etc.)
  - `pronunciation`: Pronunciation guide
  - `audiopath`: Path to audio file (if available)
  - `image_path`: Optional path to vocabulary image
  - `state`: Publication state (published/archived) - optional schema extension
  - `archived_at`: Timestamp when archived - optional schema extension
  
  Each lemma has multiple forms.
  
- **lemma_form** - Surface forms and variants of a lemma in a specific language. Stores:
  - `value`: The actual word text
  - `form_type`: Typically 'surface' for main forms
  - `script`: Writing system (e.g., 'Hebr' for Hebrew, 'Latn' for Latin)
  - `search_key`: Lowercase normalized form for searching
  - `is_primary`: Flag to identify the main form for a language

- **sense** - A meaning or definition of a lemma. One lemma can have multiple senses. Contains:
  - `gloss`: Definition text
  - `part_of_speech`: Part-of-speech category
  - `is_primary`: Flag for the primary sense

- **sense_translation** - Maps senses between languages. Enables translation relationships such as:
  - Exact translations
  - Broader/narrower meanings
  - Related concepts

- **set_item** - Links senses to word sets for learning modules.

#### Other Tables

- **users** - User accounts with preferred language and learning language preferences
- **pets** / **pet_types** - Pet ownership and pet definitions
- **word_sets** - Collections of words for learning
- **word_type** - Parts of speech (noun, verb, etc.)
- **languages** - Available languages with character codes, text direction, and CSS classes
- **sets_learned** / **words_learned** - User progress tracking

#### Translation Workflow

To find a translation for a vocabulary word:

1. Find the `lemma_form` matching the word in the learning language
2. Get the `sense` for that lemma
3. Find the translated `sense` via `sense_translation`
4. Retrieve the primary `lemma_form` for the translated sense in the preferred language

This is implemented in `quest_content.py`'s `get_vocabulary_with_translations()` function.

#### Quest Vocabulary Integration

Quest episodes reference vocabulary by **lemma ID** in their `vocabulary_target_ids` array. When rendering a quest episode:

1. Lemma IDs are validated against the canonical `lemma` table
2. The translation workflow above retrieves word + translation pairs
3. Vocabulary table is rendered directly from database results in the quest episode template

This ensures all vocabulary shown in quests is live from your word database—changes to vocabulary in the admin UI are immediately reflected in quest stories.

------

## Development

### Linux

```sh
brew install redis
```

Enable virtual environment:

```sh
python3 -m venv venv
. venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
export FLASK_APP=application
export FLASK_ENV=development # enable autoreload
```

Use `requirements.txt` for local development. Production server packages are in `requirements-prod.txt`.

### Windows (Bash)

Install [Memurai](https://docs.memurai.com/en/windows-service) (Redis-compatible) and start the service:

```sh
memurai.exe --service-start
```

Enable virtual environment:

```sh
bash scripts/dev.sh
```

For Linux deployment environments, install production packages with:

```sh
python -m pip install -r requirements-prod.txt
```

## Running

Linux:

```sh
redis-server # terminal #1
flask run # terminal #2 (venv)
```

Windows:

```sh
memurai.exe --service-start # run once to ensure service is started
bash scripts/dev.sh
```

### Deployment notes

- Set `FLASK_ENV=production` and a strong `SECRET_KEY`; the app refuses to
  start in production without one.
- Sessions are `HttpOnly` and `SameSite=Lax`. Secure cookies and HSTS are
  enabled by default in production; override with `SESSION_COOKIE_SECURE=0`
  only for plain-HTTP deployments.
- Enable `TRUST_PROXY=1` only when running behind a trusted reverse proxy.
- Request bodies (including CSV uploads) are limited to 2 MiB by default;
  adjust with `MAX_UPLOAD_BYTES`.
- Write-heavy routes have per-user/IP rate limits. Other routes use a global
  default of 120 requests per minute and 2,000 per hour, keyed by user or client
  IP; override it with `RATELIMIT_DEFAULT_LIMITS` (comma-separated limits, empty
  disables the global default). Responses include an enforced
  Content-Security-Policy; `style-src` keeps `'unsafe-inline'` because the Font
  Awesome kit injects its styles at runtime. See
  `docs/phase5-hardening-followups.md`.
- Redis remains the production default for sessions and rate limiting.

`.env.example` lists every supported variable with placeholder values. The app
does not load `.env` files itself, so copy it to your deployment's secret
location and load it as real environment variables (systemd `EnvironmentFile=`,
Docker `--env-file`, `set -a; . file; set +a`, or your platform's secret store).

See `docs/phase4-hardening.md` for the full checklist.

### Testing and a clean database

The test suite builds its own disposable database, so it does not touch
`distantlife.db` and does not require Redis:

```sh
bash scripts/bootstrap.sh # one-time setup (venv, Python deps, npm deps, seed DB)
bash scripts/test.sh      # full suite
bash scripts/test.sh --fast
ruff check .              # lint
ruff format --check .     # formatting
```

Dependencies are pinned: `requirements.txt` lists the runtime packages and
`requirements.lock` is the fully resolved set used by CI.
`requirements-dev.txt` adds Ruff and pip-audit. The GitHub Actions workflow in
`.github/workflows/ci.yml` runs the test suite on Python 3.12, runs
`ruff check` and `ruff format --check`, and verifies that `static/styles.css` is
rebuilt from the Sass sources. A weekly workflow audits the runtime lock with
`pip-audit`.

Line endings are normalized to LF by `.gitattributes` and `.editorconfig`
(Windows batch scripts would use CRLF). If an editor or tool reintroduces
CRLF, run `git add --renormalize .` to restage the LF versions.

`scripts/bootstrap.sh` creates `.local/dev.db` from `schema_current.sql` plus
`tests/fixtures/min_seed.sql`. For a Redis-free local run, source the ignored
helper instead of exporting variables by hand:

```sh
source .local/dev-env.sh
.venv/bin/flask --app application run --host 127.0.0.1 --port 5000
```

`.local/dev-env.sh` sets the development secret, the `.local/dev.db` path, the
filesystem session backend, and in-memory rate-limit storage. It also shows how
to set `RATELIMIT_DEFAULT_LIMITS="5/minute"` to test the limiter quickly.

`schema_current.sql` is the canonical structure-only schema for new databases.
The older pre-lemma `schema.sql` and retired vocabulary tooling/backups are
archived under `docs/archive/legacy-vocabulary/`. See
`docs/phase2-db-test-ci-plan.md`, `docs/phase3-ci.md`, and
`docs/vocabulary-lifecycle.md` for the database, test, CI, and vocabulary
workflow details.

## OpenCode

```sh
wsl -d Ubuntu
opencode
```

## Story generation

Quest stories, Hebrew translations, summaries, and quizzes are authored through
the admin UI and the `questgen` pipeline. The old Jupyter notebook is archived
under `docs/archive/legacy-notebook/` and is no longer part of the workflow.

```sh
scripts/questgen doctor
scripts/questgen worker
flask --app application run
```

Open `/admin/quests/` to create and review content. See
`docs/quest-authoring-pipeline.md` for the full authoring, validation, and
publish workflow.

## Testing

Run the test suite:

```sh
bash scripts/test.sh
```

Tests are located in the `tests/` directory and use Python's unittest framework.

## Translations

Get translation keys:

```python
pybabel extract -F babel.cfg -o messages.pot --input-dirs=.
# pybabel init -i messages.pot -d translations -l en # for init only
# pybabel init -i messages.pot -d translations -l he
pybabel update -i messages.pot -d translations -l en
pybabel update -i messages.pot -d translations -l he
```

After translating keys in translations folder compile .mo files:

```python
pybabel compile -d translations
```

Usage in templates with `_('Word')` or `gettext('Word')`:

```html
<h2>{{ _('Free Trial') }}</h2>
<input type="submit" value="{{ gettext('Sign up') }}"/>
```


Visit http://127.0.0.1:5000/

## Resources 

- [Front-end styling and development](https://virtual.github.io/fed-projects/04) | [GitHub Repo](https://github.com/virtual/fed-projects)
- [Figma design](https://www.figma.com/file/6ckmGH0eDFj1956hPH8n0V/DistantLife-final-CS50x?node-id=6%3A2860)
