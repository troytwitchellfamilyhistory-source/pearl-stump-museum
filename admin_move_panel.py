import re, streamlit as st
def render_admin_move_panel(get_hint, mv_tape, mv_scan, fn_map, clr_det):
    st.markdown('#### 📦 Move Item Out of Museum')
    st.caption('Moves any photo, letter, or tape into Removed_From_Museum in native format.')
    ref = st.text_input('Photo filename or Tape ID:', value=get_hint(), placeholder='e.g., RobeyStump093.tif or Tape 064', key='admin_mv_target')
    rsn = st.text_input('Reason (optional):', placeholder='e.g., Split Tape 64 and 65', key='admin_mv_reason')
    lbl = st.checkbox('If tape, also move cassette label image(s)', value=False, key='admin_mv_lbls')
    if st.checkbox('Confirm move out of active museum', key='admin_mv_confirm'):
        if st.button('📦 Move Out of Museum', use_container_width=True, key='btn_admin_mv_out'):
            s = (ref or '').strip(); sl = s.lower()
            tm = re.search(r'\d+', sl) if sl.startswith(('tape', 'stump')) else None
            if tm:
                ok, msg = mv_tape(int(tm.group(0)), reason_note=rsn, include_labels=lbl)
                st.cache_data.clear(); st.success(msg); st.rerun()
            elif sl in fn_map and fn_map[sl].get('group'):
                t = fn_map[sl]; il = 'Document' if t.get('tab') == 'docs' else 'Photo'
                ok, msg = mv_scan(t['group'], item_label=il, reason_note=rsn)
                st.cache_data.clear(); clr_det(); st.success(msg); st.rerun()
            else:
                st.error(f'Could not find {s} in active items.')
