# Local Business Finder

A small Streamlit example that uses Scrapling's `Fetcher` to query
[OpenStreetMap](https://www.openstreetmap.org/) for businesses within a city.
It can search restaurants, pharmacies, and electrical/electronics stores,
show public contact details present in OSM tags, optionally fill missing phone
and email values from business websites listed in OSM, and export the results as CSV.

OpenStreetMap is community-maintained and its business/contact coverage is
incomplete. Website enrichment only checks unique, listed business sites where a
contact value is missing. It honors each site's `robots.txt`, uses no proxy or
anti-bot bypass, checks at most the homepage and one same-site contact page, and
runs at most four sites concurrently. Results are cached for 24 hours while the
app is running. It does not search directories or infer missing contact values.
Verify website contact details before relying on them. Use the data in accordance with the
[OpenStreetMap license and attribution requirements](https://www.openstreetmap.org/copyright).
The app makes requests only when the user submits the form; do not turn it into
high-volume or unattended querying of public services or business websites.

## Run

```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

By default, the form is filled with Pune, Maharashtra, India. Select one or
more categories and search. If listings are missing contact values, choose
**Find missing phone/email on business websites** to enrich them, then use
**Download CSV** to save the results.

Run these commands from the `business_directory_app` folder (or copy its files
to the root of your own app repository).
