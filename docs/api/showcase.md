# Docs page API

The page is one document: sections in order, and a team. Admins edit a draft and publish it as a numbered version.

## Public, `/api/v1/showcase`

| Method | Path | What it does |
|---|---|---|
| GET | `/` | The published page with live numbers |
| GET | `/live` | Only the live numbers and the published version number |
| GET | `/version` | Only the number and time of the published version, so an open page can follow |
| GET | `/export.md` | The page as Markdown |

While the page is off or outside its dates, all four answer 403 `SHOWCASE_CLOSED` and send no content.

## Admin, `/api/v1/showcase/admin` (role `admin` or `super_admin`)

| Method | Path | What it does |
|---|---|---|
| GET | `/` | Draft, access, versions and what is still missing |
| GET | `/preview` | The draft as a page |
| GET | `/state` | Revision and version, so an open panel can follow |
| PUT | `/access` | `{mode: on, off or scheduled, startsAt, endsAt or durationHours}` |
| PUT | `/draft` | `{revision, doc}`; 409 `DRAFT_CHANGED` if someone saved first |
| POST | `/publish` | `{revision, note, auto}`; with `auto` changes made close together stay one version |
| POST | `/versions/{n}/restore` | Copy a version into the draft |
| POST | `/draft/built-in` | Start again from the built-in text; the team stays |
| POST | `/photos` | Raw JPG, PNG or WebP, at most 8 MB; becomes a 400 x 400 square |

Emails, photos, organisations and tasks of the team are only sent while a section shows the team.

Text may contain live numbers such as `{{live.sites}}`, `{{w.realPct}}` (wind) or `{{g.bothPct}}` (test year). HTML is rebuilt from a short list of safe tags.

## Add a new kind of section

1. Backend: add a function to `BLOCKS` in `services/showcase_live.py` if it needs live data.
2. Frontend: call `register('name', 'Label', draw)` in `js/docs/blocks.js`. It then appears in the admin panel.
