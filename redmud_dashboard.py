"""Red Mud Dispatch dashboard: Supabase Auth + RLS, Streamlit Cloud."""
import hashlib
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from supabase import create_client

st.set_page_config(page_title="Red Mud Dispatch | FY27", page_icon="📊", layout="wide")
BASE = Path(__file__).resolve().parent


def secret(name):
    try:
        return str(st.secrets["supabase"][name]).strip()
    except (KeyError, AttributeError, FileNotFoundError):
        st.error(f"Missing Streamlit Secret: [supabase] {name}")
        st.stop()


url = secret("url")
key = secret("publishable_key")
if not url.startswith("https://") or "/rest/v1" in url:
    st.error("Supabase URL must be the project root URL, without /rest/v1/.")
    st.stop()

# A client belongs to one browser session, never cache globally.
if "supabase_client" not in st.session_state:
    st.session_state.supabase_client = create_client(url, key)
sb = st.session_state.supabase_client


def sign_out():
    try:
        sb.auth.sign_out()
    except Exception:
        pass
    for k in ("supabase_client", "access_token", "refresh_token", "parsed_message", "parsed_raw"):
        st.session_state.pop(k, None)
    st.rerun()


def login():
    st.title("🔐 Red Mud Dispatch Dashboard")
    st.caption("Access is restricted to Supabase-approved users.")
    with st.form("sign_in"):
        email = st.text_input("Email address").strip()
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        if not email or not password:
            st.warning("Enter your email and password.")
            return
        try:
            response = sb.auth.sign_in_with_password({"email": email, "password": password})
            if response.session is None:
                st.error("No login session was returned.")
                return
            st.session_state.access_token = response.session.access_token
            st.session_state.refresh_token = response.session.refresh_token
            st.rerun()
        except Exception as exc:
            st.error(f"Sign-in failed ({type(exc).__name__}). Check your credentials.")


if not st.session_state.get("access_token"):
    login()
    st.stop()

# Refresh token and verify identity separately. Never expose token contents.
try:
    auth_result = sb.auth.set_session(
        st.session_state.access_token,
        st.session_state.refresh_token,
    )
    if auth_result.session is None:
        raise RuntimeError("Supabase returned no session")
    st.session_state.access_token = auth_result.session.access_token
    st.session_state.refresh_token = auth_result.session.refresh_token
    current_user = sb.auth.get_user(st.session_state.access_token).user
    if current_user is None:
        raise RuntimeError("Supabase returned no user")
except Exception as exc:
    st.error(f"Session verification failed ({type(exc).__name__}).")
    if st.button("Clear session and sign in again"):
        sign_out()
    st.stop()

# .maybe_single() avoids an exception when no approval row exists.
try:
    access_result = (
        sb.table("dashboard_users")
        .select("role,active")
        .eq("user_id", str(current_user.id))
        .maybe_single()
        .execute()
    )
    access = access_result.data
except Exception as exc:
    st.error(f"Role verification failed ({type(exc).__name__}).")
    st.info("Check dashboard_users RLS: the signed-in user must be able to SELECT their own row.")
    if st.button("Sign out"):
        sign_out()
    st.stop()

if not access or not access.get("active") or access.get("role") not in ("admin", "viewer"):
    st.error("Your Supabase account is authenticated but is not approved for this dashboard.")
    if st.button("Sign out"):
        sign_out()
    st.stop()

is_admin = access["role"] == "admin"
with st.sidebar:
    st.success(f"Signed in: {current_user.email}")
    st.caption(f"Role: {access['role']}")
    if st.button("Sign out", key="sidebar_signout"):
        sign_out()
    st.divider()
    tadipatri_cap = st.number_input("Tadipatri annual subsidy cap (MT)", 0, 1000000, 250000, 1000)
    malkhed_cap = st.number_input("Malkhed annual subsidy cap (MT)", 0, 1000000, 75000, 1000)

ALIASES = {
    "SAGAR": "SAGAR CEMENTS LIMITED",
    "JSW": "JSW CEMENT LTD.",
    "JAYJYOTI": "SREE JAYAJOTHI CEMENTS PVT.LTD.",
    "JAYAJOTHI": "SREE JAYAJOTHI CEMENTS PVT.LTD.",
    "TADIPATRI": "ULTRATECH CEMENT LIMITED- TADIPATRI",
    "MALKHED": "ULTRATECH CEMENT LTD,GULBARGA",
    "PETNIKOTA": "ULTRATECH CEMENT LTD,PATNIKOTA",
    "PATNIKOTA": "ULTRATECH CEMENT LTD,PATNIKOTA",
    "DALMIA": "DALMIA CEMENT (BHARAT) LTD.Kadapa",
    "INDIA CEMENTS": "THE INDIA CEMENTS LTD",
}
EXAMPLE = """*Red mud Dispatches* *Dt. 29-12-2026*
Today Qty - 2486 MT
Todate Qty - 69642 MT
Today's No.of vehicle is 70 No's
*Customerwise Red Mud Dispatch Report*
- SAGAR - 71 MT
- JSW - 464 MT
- JAYJYOTI - 107 MT
- TADIPATRI - 1610 MT
- DALMIA - 234 MT"""


def parse_message(text):
    date_match = re.search(r"\b(\d{1,2})\s*[-/]\s*(\d{1,2})\s*[-/]\s*(20\d{2})\b", text)
    if not date_match:
        raise ValueError("No dispatch date found in DD-MM-YYYY format")
    day, month, year = map(int, date_match.groups())
    date = datetime(year, month, day).strftime("%Y-%m-%d")

    def extract(pattern):
        match = re.search(pattern, text, re.I)
        return float(match.group(1).replace(",", "")) if match else None

    reported = extract(r"Today\s*Qty\s*[-:]\s*([\d,]+(?:\.\d+)?)")
    mtd = extract(r"Todate\s*Qty\s*[-:]\s*([\d,]+(?:\.\d+)?)")
    vehicles = extract(r"Today.s\s*No\.?\s*of\s*vehicle\s*(?:is)?\s*([\d,]+)")
    lines = []
    for line in text.splitlines():
        m = re.match(r"^\s*[-•]\s*([A-Za-z][A-Za-z\s.&]*)\s*[-:]\s*([\d,]+(?:\.\d+)?)\s*(?:MT)?\s*$", line.strip(), re.I)
        if m:
            alias = m.group(1).strip().upper()
            lines.append({"date": date, "plant": ALIASES.get(alias, alias), "qty_mt": float(m.group(2).replace(",", "")), "recognized": alias in ALIASES})
    if not lines:
        raise ValueError("No customer-wise quantities found")
    if len({x["plant"] for x in lines}) != len(lines):
        raise ValueError("Duplicate customer in the same message")
    return {"date": date, "reported": reported, "mtd": mtd, "vehicles": vehicles, "lines": lines}


def fetch(table, columns="*"):
    # RLS restricts every query to approved users.
    return sb.table(table).select(columns).limit(10000).execute().data or []


def load_csv(name, columns):
    path = BASE / name
    if path.exists():
        return pd.read_csv(path)
    st.warning(f"Missing optional historical file: {name}. Upload it to GitHub to show historical metrics.")
    return pd.DataFrame(columns=columns)


monthly = load_csv("redmud_monthly_baseline.csv", ["month", "plant", "qty_mt", "rate_rs_mt", "amount_rs", "category"])
financial = load_csv("redmud_financial_baseline.csv", ["month", "generation_mt", "dispatch_mt", "revenue_lakh", "subsidy_lakh", "net_lakh"])
inputs_baseline = load_csv("redmud_monthly_inputs.csv", ["month", "generation_mt", "shifting_cost_lakh", "loading_cost_lakh"])

st.title("Red Mud Dispatch & Sales Intelligence")
st.caption("FY 2026–27 | Historical monthly records + approved WhatsApp dispatch updates")
tab_dash, tab_whatsapp, tab_cost, tab_export = st.tabs(["📊 Performance", "📩 WhatsApp intake", "💰 Monthly costs", "📁 Records & exports"])

with tab_whatsapp:
    st.subheader("Forwarded WhatsApp message extraction")
    text = st.text_area("Paste the dispatch message", value=EXAMPLE, height=245)
    if st.button("Extract and review"):
        try:
            st.session_state.parsed_message = parse_message(text)
            st.session_state.parsed_raw = text
        except Exception as exc:
            st.session_state.pop("parsed_message", None)
            st.error(str(exc))
    p = st.session_state.get("parsed_message")
    if p:
        details = pd.DataFrame(p["lines"])
        st.dataframe(details, hide_index=True, use_container_width=True)
        st.write(f"Date: **{p['date']}** | Daily reported: **{p['reported']} MT** | MTD: **{p['mtd']} MT** | Vehicles: **{p['vehicles']}**")
        total = details["qty_mt"].sum()
        good = p["reported"] is not None and abs(total - p["reported"]) < 0.5 and details["recognized"].all()
        if not good:
            st.error(f"Review required: customer total {total:,.2f} MT; verify reported total and unknown aliases.")
        else:
            st.success("Customer-wise total reconciles with reported dispatch.")
            if st.button("Approve and save", disabled=not is_admin, type="primary"):
                fingerprint = p["date"] + "|" + repr(sorted((x["plant"], x["qty_mt"]) for x in p["lines"]))
                key_id = hashlib.sha256(fingerprint.encode()).hexdigest()
                try:
                    if sb.table("dispatch_messages").select("id").eq("id", key_id).execute().data:
                        st.warning("This dispatch has already been recorded.")
                    else:
                        sb.table("dispatch_messages").insert({"id": key_id, "date": p["date"], "raw": st.session_state.parsed_raw, "reported_today": p["reported"], "reported_mtd": p["mtd"], "vehicles": p["vehicles"], "created_by": str(current_user.id)}).execute()
                        try:
                            sb.table("dispatch_lines").insert([{"message_id": key_id, "date": x["date"], "plant": x["plant"], "qty_mt": x["qty_mt"]} for x in p["lines"]]).execute()
                        except Exception:
                            sb.table("dispatch_messages").delete().eq("id", key_id).execute()
                            raise
                        st.success("Saved to Supabase.")
                        st.rerun()
                except Exception as exc:
                    st.error(f"Save failed ({type(exc).__name__}). Check RLS and table permissions.")

with tab_dash:
    if not financial.empty:
        known = financial.dropna(subset=["dispatch_mt"])
        revenue = pd.to_numeric(known["revenue_lakh"], errors="coerce").sum()
        subsidy = pd.to_numeric(known["subsidy_lakh"], errors="coerce").sum()
        a, b, c, d = st.columns(4)
        a.metric("Monthly-baseline dispatch", f"{known['dispatch_mt'].sum():,.0f} MT")
        b.metric("Revenue", f"₹{revenue:,.2f} lakh")
        c.metric("Subsidy", f"₹{subsidy:,.2f} lakh")
        d.metric("Net revenue", f"₹{revenue-subsidy:,.2f} lakh")
        st.caption("Baseline monthly actuals through the last populated month; daily updates are not added twice.")
    if not monthly.empty:
        monthly["qty_mt"] = pd.to_numeric(monthly["qty_mt"], errors="coerce").fillna(0)
        plant_totals = monthly.groupby("plant")["qty_mt"].sum().sort_values(ascending=False)
        st.subheader("Cumulative cement-plant dispatch")
        st.plotly_chart(px.bar(plant_totals.reset_index(), x="plant", y="qty_mt", labels={"qty_mt": "Dispatch (MT)", "plant": "Plant"}), use_container_width=True)
        if plant_totals.sum() > 0:
            share = (100 * plant_totals / plant_totals.sum()).rename("Share %")
            st.subheader("% share of cement-plant dispatch")
            st.plotly_chart(px.bar(share.reset_index(), x="plant", y="Share %"), use_container_width=True)
        ut = monthly[monthly["plant"].str.contains("ULTRATECH", case=False, na=False)].copy()
        if not ut.empty:
            def unit(name):
                name = name.upper()
                if "TADIPATRI" in name: return "Tadipatri"
                if "GULBARGA" in name or "MALKHED" in name: return "Malkhed"
                if "PATNIKOTA" in name or "PETNIKOTA" in name: return "Petnikota"
                return "Other UltraTech"
            ut["unit"] = ut["plant"].map(unit)
            grouped = ut.pivot_table(index="month", columns="unit", values="qty_mt", aggfunc="sum", fill_value=0).sort_index()
            for col in ("Tadipatri", "Malkhed", "Petnikota", "Other UltraTech"):
                if col not in grouped: grouped[col] = 0.0
            grouped["UltraTech total"] = grouped[["Tadipatri", "Malkhed", "Petnikota", "Other UltraTech"]].sum(axis=1)
            for unit_name, cap in (("Tadipatri", tadipatri_cap), ("Malkhed", malkhed_cap)):
                cumulative = grouped[unit_name].cumsum().clip(upper=cap)
                grouped[f"{unit_name} eligible"] = cumulative.diff().fillna(cumulative.iloc[0]).clip(lower=0)
            grouped["With subsidy eligible"] = grouped["Tadipatri eligible"] + grouped["Malkhed eligible"]
            st.subheader("UltraTech total vs subsidy-eligible dispatch")
            options = ["UltraTech total", "With subsidy eligible", "Tadipatri", "Malkhed", "Petnikota"]
            chosen = st.multiselect("Graph series", options, default=options[:2])
            cumulative_view = st.toggle("FY cumulative", value=True)
            if chosen:
                chart = grouped[chosen].cumsum() if cumulative_view else grouped[chosen]
                plot = chart.reset_index().melt("month", var_name="Series", value_name="MT")
                st.plotly_chart(px.line(plot, x="month", y="MT", color="Series", markers=True), use_container_width=True)
            st.caption("Annual eligibility caps are planning controls; confirm actual contractual balances before booking subsidy.")
            st.dataframe(grouped.reset_index(), hide_index=True, use_container_width=True)
    try:
        daily = pd.DataFrame(fetch("dispatch_lines", "date,plant,qty_mt"), columns=["date", "plant", "qty_mt"])
        if not daily.empty:
            st.subheader("Approved WhatsApp dispatch ledger")
            st.metric("Recorded daily dispatch", f"{pd.to_numeric(daily['qty_mt']).sum():,.0f} MT")
            st.dataframe(daily, hide_index=True, use_container_width=True)
            st.warning("Daily records are separate from monthly historical totals until reconciled.")
    except Exception as exc:
        st.error(f"Unable to read dispatch ledger ({type(exc).__name__}).")

with tab_cost:
    st.subheader("Generation, shifting and loading costs")
    st.caption("Baseline values from Cost Slide Data; admin-approved updates are stored in Supabase.")
    columns = ["month", "generation_mt", "shifting_cost_lakh", "loading_cost_lakh"]
    try:
        approved = pd.DataFrame(fetch("monthly_inputs", ",".join(columns)), columns=columns)
    except Exception as exc:
        approved = pd.DataFrame(columns=columns)
        st.error(f"Cannot load approved monthly inputs ({type(exc).__name__}).")
    combined = inputs_baseline.copy()
    if not approved.empty:
        combined = pd.concat([combined, approved], ignore_index=True).drop_duplicates("month", keep="last")
    if not combined.empty:
        combined["handling_cost_lakh"] = pd.to_numeric(combined["shifting_cost_lakh"], errors="coerce") + pd.to_numeric(combined["loading_cost_lakh"], errors="coerce")
        if not financial.empty:
            dispatch = financial[["month", "dispatch_mt"]].copy()
            dispatch["month"] = pd.to_datetime(dispatch["month"]).dt.strftime("%Y-%m")
            combined = combined.merge(dispatch, on="month", how="left")
            combined["dispatch_vs_generation_pct"] = 100 * combined["dispatch_mt"] / pd.to_numeric(combined["generation_mt"], errors="coerce").replace(0, float("nan"))
            combined["handling_rs_per_mt"] = 100000 * combined["handling_cost_lakh"] / combined["dispatch_mt"].replace(0, float("nan"))
        st.dataframe(combined.sort_values("month"), hide_index=True, use_container_width=True)
        st.download_button("Export cost analysis", combined.to_csv(index=False), "redmud_cost_analysis.csv", "text/csv")
    if is_admin:
        upload = st.file_uploader("Upload monthly updates (CSV/XLSX)", type=["csv", "xlsx"])
        if upload is not None:
            try:
                incoming = pd.read_csv(upload) if upload.name.lower().endswith(".csv") else pd.read_excel(upload)
                if not set(columns).issubset(incoming.columns):
                    raise ValueError("Required columns: " + ", ".join(columns))
                incoming = incoming[columns].copy()
                incoming["month"] = pd.to_datetime(incoming["month"], errors="coerce").dt.strftime("%Y-%m")
                for col in columns[1:]: incoming[col] = pd.to_numeric(incoming[col], errors="coerce")
                if incoming.isna().any().any() or incoming["month"].duplicated().any() or (incoming[columns[1:]] < 0).any().any():
                    raise ValueError("Invalid, negative, missing or duplicate month/value")
                st.dataframe(incoming, hide_index=True, use_container_width=True)
                if st.button("Approve monthly upload"):
                    sb.table("monthly_inputs").upsert(incoming.to_dict("records"), on_conflict="month").execute()
                    st.success("Monthly inputs saved to Supabase.")
                    st.rerun()
            except Exception as exc:
                st.error(f"Monthly upload: {exc}")

with tab_export:
    st.subheader("Data exports")
    for label, frame, filename in (("Customer baseline", monthly, "customer_baseline.csv"), ("Financial baseline", financial, "financial_baseline.csv")):
        if not frame.empty:
            st.download_button(label, frame.to_csv(index=False), filename, "text/csv")
    try:
        messages = pd.DataFrame(fetch("dispatch_messages", "date,reported_today,reported_mtd,vehicles,raw"))
        if not messages.empty:
            st.dataframe(messages, hide_index=True, use_container_width=True)
            st.download_button("Approved WhatsApp messages", messages.to_csv(index=False), "whatsapp_messages.csv", "text/csv")
    except Exception as exc:
        st.error(f"Cannot export messages ({type(exc).__name__}).")
