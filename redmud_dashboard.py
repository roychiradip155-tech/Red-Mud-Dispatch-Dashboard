import streamlit as st
import pandas as pd
import re,hashlib
from pathlib import Path
from datetime import datetime
BASE=Path(__file__).resolve().parent
DB=BASE/'redmud_updates.sqlite'
st.set_page_config(page_title='Red Mud Dispatch Intelligence',layout='wide',page_icon='📊')

# Supabase Auth: accounts are created by the administrator only.
from supabase import create_client
try:
    url=st.secrets['supabase']['url']
    key=st.secrets['supabase']['publishable_key']
except Exception:
    st.error('Supabase configuration missing in Streamlit Secrets.')
    st.stop()

# Never cache a user-authenticated Supabase client across sessions.
if 'sb' not in st.session_state:
    st.session_state.sb=create_client(url,key)
sb=st.session_state.sb

def logout():
    try: sb.auth.sign_out()
    except Exception: pass
    for k in ['sb','access_token','refresh_token','role']:
        st.session_state.pop(k,None)
    st.rerun()

if not st.session_state.get('access_token'):
    st.title('Red Mud Dispatch | Authorized Login')
    with st.form('login'):
        email=st.text_input('Approved email address')
        password=st.text_input('Password',type='password')
        submit=st.form_submit_button('Sign in')
    if submit:
        try:
            response=sb.auth.sign_in_with_password({'email':email.strip(),'password':password})
            if not response.session: raise ValueError('No valid session')
            st.session_state.access_token=response.session.access_token
            st.session_state.refresh_token=response.session.refresh_token
            st.rerun()
        except Exception:
            st.error('Login failed. Check your credentials or contact the administrator.')
    st.stop()

try:
    session=sb.auth.set_session(st.session_state.access_token,st.session_state.refresh_token)
    st.session_state.access_token=session.session.access_token
    st.session_state.refresh_token=session.session.refresh_token
    user=sb.auth.get_user().user
    if user is None or not user.email: raise ValueError('No authenticated identity')
    user_email=user.email.lower()
    role_response=sb.table('dashboard_users').select('role,active').eq('user_id',str(user.id)).single().execute()
    access=role_response.data
    if not access or not access['active'] or access['role'] not in ('admin','viewer'):
        st.error('Your account is not approved for this dashboard.')
        if st.button('Sign out'):logout()
        st.stop()
    can_edit=access['role']=='admin'
except Exception:
    st.error('Session expired or account access cannot be verified. Sign in again.')
    if st.button('Return to login'):logout()
    st.stop()
with st.sidebar:
    st.caption(f'Signed in: {user_email} ({access["role"]})')
    if st.button('Sign out'):logout()

st.title('Red Mud Dispatch & Sales Intelligence')
st.caption('FY 2026-27 | Excel historical baseline + WhatsApp-forwarded dispatch updates')
@st.cache_data
def load():
 return pd.read_csv(BASE/'redmud_monthly_baseline.csv'),pd.read_csv(BASE/'redmud_financial_baseline.csv')
monthly,fin=load()
ALIASES={'SAGAR':'SAGAR CEMENTS LIMITED','JSW':'JSW CEMENT LTD.','JAYJYOTI':'SREE JAYAJOTHI CEMENTS PVT.LTD.','JAYAJOTHI':'SREE JAYAJOTHI CEMENTS PVT.LTD.','TADIPATRI':'ULTRATECH CEMENT LIMITED- TADIPATRI','DALMIA':'DALMIA CEMENT (BHARAT) LTD.Kadapa','MALKHED':'ULTRATECH CEMENT LTD,GULBARGA','PETNIKOTA':'ULTRATECH CEMENT LTD,PATNIKOTA','PATNIKOTA':'ULTRATECH CEMENT LTD,PATNIKOTA','INDIA CEMENTS':'THE INDIA CEMENTS LTD'}
DEFAULT='''*Red mud Dispatches* *Dt. 29-12-2026*\nToday Qty - 2486 MT\nTodate Qty - 69642 MT\nToday's No.of vehicle is 70 No's\n*Customerwise Red Mud Dispatch Report* dt.29-12 -2026\n- SAGAR - 71 MT\n- JSW - 464 MT\n- JAYJYOTI - 107 MT\n- TADIPATRI - 1610 MT\n- DALMIA - 234 MT'''
def parse(t):
 d=re.search(r'\b(?:dt\.?\s*)?(\d{1,2})[-/](\d{1,2})[-/](20\d{2})',t,re.I)
 if not d:raise ValueError('Dispatch date not found (DD-MM-YYYY).')
 date=f'{int(d[3]):04d}-{int(d[2]):02d}-{int(d[1]):02d}'
 datetime.strptime(date,'%Y-%m-%d')
 def number(pattern):
  m=re.search(pattern,t,re.I);return float(m.group(1).replace(',','')) if m else None
 total=number(r'Today\s*Qty\s*[-:]\s*([\d,]+(?:\.\d+)?)')
 todate=number(r'Todate\s*Qty\s*[-:]\s*([\d,]+(?:\.\d+)?)')
 vehicles=number(r"Today.s\s*No\.?\s*of\s*vehicle\s*(?:is)?\s*([\d,]+)")
 lines=[]
 for raw in t.splitlines():
  m=re.match(r'^\s*[-•]\s*([A-Za-z][A-Za-z\s.&]*)\s*[-:]\s*([\d,]+(?:\.\d+)?)\s*(?:MT|T)?\s*$',raw.strip(),re.I)
  if m:
   alias=m.group(1).strip().upper();plant=ALIASES.get(alias)
   lines.append({'date':date,'plant':plant or alias,'qty_mt':float(m.group(2).replace(',','')),'matched':bool(plant)})
 if not lines:raise ValueError('No customer quantities found.')
 return {'date':date,'reported_today_mt':total,'reported_mtd_mt':todate,'vehicles':vehicles,'lines':lines,'sum_mt':sum(v['qty_mt'] for v in lines)}
def get_rows(table,columns='*'):
    return sb.table(table).select(columns).limit(10000).execute().data or []

def save_message(key,p,raw):
    if sb.table('dispatch_messages').select('id').eq('id',key).execute().data:
        return False
    sb.table('dispatch_messages').insert({'id':key,'date':p['date'],'raw':raw,'reported_today':p['reported_today_mt'],'reported_mtd':p['reported_mtd_mt'],'vehicles':p['vehicles'],'created_by':str(user.id)}).execute()
    try:
        sb.table('dispatch_lines').insert([{'message_id':key,'date':x['date'],'plant':x['plant'],'qty_mt':x['qty_mt']} for x in p['lines']]).execute()
    except Exception:
        sb.table('dispatch_messages').delete().eq('id',key).execute()
        raise
    return True

with tab2:
 text=st.text_area('Paste forwarded WhatsApp dispatch message',DEFAULT,height=240)
 if st.button('Extract and review',type='primary'):
  try:st.session_state['parsed']=parse(text);st.session_state['raw']=text
  except ValueError as e:st.error(str(e))
 p=st.session_state.get('parsed')
 if p:
  st.subheader('Extracted dispatch')
  st.write('Date:',p['date'],'| Reported daily:',p['reported_today_mt'],'MT | MTD:',p['reported_mtd_mt'],'MT | Vehicles:',p['vehicles'])
  st.dataframe(pd.DataFrame(p['lines']),use_container_width=True,hide_index=True)
  if p['reported_today_mt'] is None or abs(p['sum_mt']-p['reported_today_mt'])>0.5:st.error(f"Customer sum {p['sum_mt']:,.1f} MT does not reconcile with reported daily total. Resolve before saving.")
  elif not all(x['matched'] for x in p['lines']):st.warning('Unknown plant alias. Add it to ALIASES before saving.')
  else:
   st.success('Customer total reconciles with daily total.')
   if st.button('Approve and save dispatch',disabled=not can_edit):
    key=hashlib.sha256((p['date']+'|'+str(sorted((x['plant'],x['qty_mt']) for x in p['lines']))).encode()).hexdigest()
    try:
     if save_message(key,p,st.session_state['raw']):
      st.success('Dispatch saved to Supabase.');st.rerun()
     else: st.warning('Duplicate message already saved.')
    except Exception as exc:st.error(f'Unable to save dispatch: {exc}')
with tab1:
 known=fin.dropna(subset=['dispatch_mt'])
 total_dispatch=known['dispatch_mt'].sum();revenue=known['revenue_lakh'].sum();subsidy=known['subsidy_lakh'].sum()
 c1,c2,c3,c4=st.columns(4)
 c1.metric('Apr-Nov dispatch',f'{total_dispatch:,.0f} MT');c2.metric('Gross revenue',f'₹{revenue:,.2f} lakh');c3.metric('Subsidy',f'₹{subsidy:,.2f} lakh');c4.metric('Net revenue',f'₹{revenue-subsidy:,.2f} lakh')
 st.caption('Financial KPIs use the cost-sheet monthly actuals through November only. December financial figures are pending reconciliation.')
 st.subheader('FY customer-wise cumulative dispatch (monthly sales workbook)')
 cust=monthly.groupby('plant',as_index=False)['qty_mt'].sum().sort_values('qty_mt',ascending=False)
 st.bar_chart(cust.set_index('plant')['qty_mt'],horizontal=True)
 st.dataframe(cust.rename(columns={'plant':'Cement plant','qty_mt':'FY dispatch MT'}),hide_index=True,use_container_width=True)
 st.subheader('UltraTech dispatch and subsidy eligibility')
 ut=monthly[monthly['plant'].str.contains('ULTRATECH',case=False,na=False)].copy()
 ut['unit']=ut['plant'].str.upper().map(lambda v:'Tadipatri' if 'TADIPATRI' in v else ('Malkhed' if 'GULBARGA' in v or 'MALKHED' in v else ('Petnikota' if 'PATNIKOTA' in v or 'PETNIKOTA' in v else 'Other UltraTech')))
 ut['month']=pd.to_datetime(ut['month'])
 ut_month=ut.pivot_table(index='month',columns='unit',values='qty_mt',aggfunc='sum',fill_value=0).sort_index()
 for unit in ['Tadipatri','Malkhed','Petnikota']:
  if unit not in ut_month:ut_month[unit]=0.0
 ut_month['UltraTech total']=ut_month[['Tadipatri','Malkhed','Petnikota']].sum(axis=1)
 # Apply annual limits chronologically; zero-value Petnikota never qualifies.
 ut_month['Tadipatri subsidized']=ut_month['Tadipatri'].cumsum().clip(upper=cap_t).diff().fillna(min(ut_month['Tadipatri'].iloc[0],cap_t)).clip(lower=0)
 ut_month['Malkhed subsidized']=ut_month['Malkhed'].cumsum().clip(upper=cap_m).diff().fillna(min(ut_month['Malkhed'].iloc[0],cap_m)).clip(lower=0)
 ut_month['With subsidy']=ut_month['Tadipatri subsidized']+ut_month['Malkhed subsidized']
 ut_month['Zero value UltraTech']=ut_month['Petnikota']
 import plotly.express as px
 selected=st.multiselect('Show dispatch series',['UltraTech total','With subsidy','Tadipatri','Malkhed','Petnikota'],default=['UltraTech total','With subsidy'])
 cumulative=st.toggle('Cumulative FY dispatch',value=True)
 if selected:
  plotted=ut_month[selected].cumsum() if cumulative else ut_month[selected]
  fig=px.line(plotted.reset_index().melt('month',var_name='Series',value_name='MT'),x='month',y='MT',color='Series',markers=True,title='UltraTech: total vs subsidized dispatch')
  fig.update_layout(hovermode='x unified',xaxis_title='Month',yaxis_title='Quantity (MT)')
  st.plotly_chart(fig,use_container_width=True)
 a,b,c=st.columns(3)
 a.metric('UltraTech total',f"{ut_month['UltraTech total'].sum():,.0f} MT")
 b.metric('Eligible subsidy dispatch',f"{ut_month['With subsidy'].sum():,.0f} MT")
 c.metric('Petnikota zero-value',f"{ut_month['Zero value UltraTech'].sum():,.0f} MT")
 st.caption('Subsidy eligibility assumes annual limits reset on 1 April and uses 250,000 MT Tadipatri / 75,000 MT Malkhed. Contract balance and any prior-period carryover must be confirmed before financial booking.')
 st.dataframe(ut_month.reset_index(),hide_index=True,use_container_width=True)
 st.subheader('Percentage dispatch to cement plants')
 total_plant=monthly.groupby('plant')['qty_mt'].sum().sort_values(ascending=False)
 shares=(100*total_plant/total_plant.sum()).rename('Dispatch share %')
 st.plotly_chart(px.bar(shares.reset_index(),x='plant',y='Dispatch share %',title='Customer share of FY red mud dispatch',labels={'plant':'Cement plant'}),use_container_width=True)
 st.dataframe(shares.reset_index(),hide_index=True,use_container_width=True)
 zero=monthly[monthly['plant'].str.contains('PATNIKOTA|PETNIKOTA|INDIA CEMENTS',case=False,na=False)]
 st.metric('Zero-value dispatch: Petnikota + India Cements',f"{zero.qty_mt.sum():,.0f} MT")
 st.caption('Dispatch share % = customer dispatch / all customer dispatch. This is different from red mud utilization % = total dispatch / generation.')
 st.subheader('Monthly performance')
 st.line_chart(known.set_index('month')[['generation_mt','dispatch_mt']])
 st.dataframe(fin,use_container_width=True,hide_index=True)
 updates=pd.DataFrame(get_rows('dispatch_lines','date,plant,qty_mt'),columns=['date','plant','qty_mt'])
 if not updates.empty:
  st.subheader('Approved WhatsApp dispatch (separate ledger)')
  st.metric('WhatsApp-recorded dispatch',f"{updates.qty_mt.sum():,.0f} MT")
  st.dataframe(updates,use_container_width=True,hide_index=True)
  st.warning('Do not add this daily ledger to monthly baseline totals for overlapping months. Reconcile at month-end to prevent double counting.')
with tab3:
 st.subheader('Source and reconciliation records')
 st.download_button('Download customer monthly baseline CSV',monthly.to_csv(index=False),'customer_monthly_baseline.csv','text/csv')
 st.download_button('Download financial baseline CSV',fin.to_csv(index=False),'financial_baseline.csv','text/csv')
 messages=pd.DataFrame(get_rows('dispatch_messages','date,reported_today,reported_mtd,vehicles,raw'),columns=['date','reported_today','reported_mtd','vehicles','raw'])
 if not messages.empty:
  st.dataframe(messages,use_container_width=True,hide_index=True)
  st.download_button('Download approved message ledger',messages.to_csv(index=False),'whatsapp_messages.csv','text/csv')
 st.markdown('**Accounting definitions**: Net revenue = gross sales revenue − subsidy. Paid sale MT excludes zero-rate and subsidized dispatch. % Sale = total dispatch ÷ red mud generation × 100. Subsidy cap must be checked against actual contract balance; daily message amounts are not automatically booked to financials.')


with tab4:
 st.subheader('Monthly generation, shifting and loading costs')
 if not can_edit: st.caption('Viewer access: only administrators can approve and save updates.')
 st.info('FY27 values through November are included in the bundled baseline. Upload approved updates to Supabase to replace or extend these values.')
 st.write('Upload an Excel or CSV with columns: month, generation_mt, shifting_cost_lakh, loading_cost_lakh. Month can be YYYY-MM or YYYY-MM-DD. All amounts in ₹ lakh.')
 template=pd.DataFrame(columns=['month','generation_mt','shifting_cost_lakh','loading_cost_lakh'])
 st.download_button('Download input template',template.to_csv(index=False),'redmud_monthly_input_template.csv','text/csv')
 file=st.file_uploader('Monthly input file',type=['csv','xlsx'],key='monthly_inputs')
 if file:
  try:
   incoming=pd.read_csv(file) if file.name.lower().endswith('.csv') else pd.read_excel(file)
   required=['month','generation_mt','shifting_cost_lakh','loading_cost_lakh']
   missing=[c for c in required if c not in incoming.columns]
   if missing:st.error('Missing columns: '+', '.join(missing))
   else:
    incoming=incoming[required].copy()
    incoming['month']=pd.to_datetime(incoming['month'],errors='coerce').dt.to_period('M').astype(str)
    for col in required[1:]:incoming[col]=pd.to_numeric(incoming[col],errors='coerce')
    invalid=incoming[required].isna().any(axis=1)|incoming['month'].eq('NaT')|incoming['month'].duplicated()|(incoming[required[1:]]<0).any(axis=1)
    st.dataframe(incoming,hide_index=True,use_container_width=True)
    if invalid.any():st.error('Fix missing, duplicate, negative or invalid monthly values before saving.')
    elif st.button('Approve monthly input',disabled=not can_edit):
     sb.table('monthly_inputs').upsert(incoming.to_dict('records'),on_conflict='month').execute()
     st.success('Monthly inputs saved to the dashboard folder.');st.rerun()
  except Exception as e:st.error(f'Unable to read input: {e}')
 inp=pd.DataFrame(get_rows('monthly_inputs'),columns=['month','generation_mt','shifting_cost_lakh','loading_cost_lakh'])
 if inp.empty:
  inp=pd.read_csv(BASE/'redmud_monthly_inputs.csv')
 if not inp.empty:
  joined=fin.copy();joined['month']=pd.to_datetime(joined['month']).dt.to_period('M').astype(str)
  joined=joined.merge(inp,on='month',how='outer',suffixes=('_baseline',''))
  joined['generation_used_mt']=joined['generation_mt'].combine_first(joined['generation_mt_baseline'])
  joined['dispatch_pct_of_generation']=100*joined['dispatch_mt']/joined['generation_used_mt'].replace(0,float('nan'))
  joined['total_handling_cost_lakh']=joined['shifting_cost_lakh']+joined['loading_cost_lakh']
  joined['handling_cost_rs_mt']=joined['total_handling_cost_lakh']*100000/joined['dispatch_mt'].replace(0,float('nan'))
  st.subheader('Monthly dispatch, generation and handling costs')
  st.dataframe(joined,hide_index=True,use_container_width=True)
  st.download_button('Download monthly cost analysis',joined.to_csv(index=False),'redmud_monthly_cost_analysis.csv','text/csv')
