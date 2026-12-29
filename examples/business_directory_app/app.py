import csv
import io

import streamlit as st

from contact_enrichment import enrich_missing_contacts
from directory_search import CATEGORIES, search_businesses

st.set_page_config(page_title="Local Business Finder", layout="wide")
st.title("Local Business Finder")
st.write(
    "Search OpenStreetMap for restaurants, pharmacies, and electrical stores. "
    "Phone numbers and email addresses can come from OSM or the business's listed website."
)

with st.form("business-search"):
    city = st.text_input("City", value="Pune")
    state = st.text_input("State / region", value="Maharashtra")
    country = st.text_input("Country", value="India")
    categories = st.multiselect(
        "Business categories",
        options=list(CATEGORIES),
        default=list(CATEGORIES),
    )
    submitted = st.form_submit_button("Search")

if submitted:
    st.session_state.pop("businesses", None)
    st.session_state.pop("search_location", None)
    try:
        searched_location, businesses = search_businesses(
            city, state, country, categories
        )
    except (ValueError, RuntimeError) as error:
        st.error(str(error))
    else:
        st.session_state["businesses"] = businesses
        st.session_state["search_location"] = searched_location

if "businesses" in st.session_state:
    businesses = st.session_state["businesses"]
    searched_location = st.session_state["search_location"]
    st.subheader(f"Results for {searched_location}")

    eligible_count = sum(
        bool(business.get("website"))
        and (not business.get("phone") or not business.get("email"))
        for business in businesses
    )
    if eligible_count:
        st.caption(
            f"{len(businesses)} listing(s) found. {eligible_count} have a listed "
            "website and are missing at least one contact field."
        )
        st.write(
            "Website checks are optional. The app checks each distinct site once, "
            "honors robots.txt, and checks at most its homepage and one same-site "
            "contact page. Up to four sites are checked at a time; repeated results "
            "are cached for 24 hours."
        )
        if st.button("Find missing phone/email on business websites"):
            progress_bar = st.progress(0)
            progress_message = st.empty()

            def update_progress(completed: int, total: int) -> None:
                progress_bar.progress(completed / total)
                progress_message.write(f"Checked {completed} of {total} websites…")

            try:
                businesses, summary = enrich_missing_contacts(
                    businesses,
                    progress_callback=update_progress,
                )
            except RuntimeError as error:
                st.error(f"Website enrichment stopped: {error}")
            else:
                st.session_state["businesses"] = businesses
                st.success(
                    f"Checked {summary['websites_checked']} distinct website(s); "
                    f"found {summary['phones_added']} phone number(s) and "
                    f"{summary['emails_added']} email address(es)."
                )
    else:
        st.caption(f"{len(businesses)} listing(s) found.")
        st.info("No listed websites are missing phone/email details to check.")

    if businesses:
        for category in categories:
            category_businesses = [
                business for business in businesses
                if business["category"] == category
            ]
            st.markdown(f"### {category} ({len(category_businesses)})")
            if category_businesses:
                st.dataframe(
                    category_businesses,
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.info(f"No {category.lower()} found for this location.")

        csv_buffer = io.StringIO()
        writer = csv.DictWriter(csv_buffer, fieldnames=businesses[0].keys())
        writer.writeheader()
        writer.writerows(businesses)
        st.download_button(
            "Download CSV",
            data=csv_buffer.getvalue().encode("utf-8-sig"),
            file_name="businesses.csv",
            mime="text/csv",
        )
    else:
        st.info("No matching listings were found for this location.")

st.divider()
st.caption(
    "Data © OpenStreetMap contributors · "
    "[OpenStreetMap copyright and license](https://www.openstreetmap.org/copyright)"
)
