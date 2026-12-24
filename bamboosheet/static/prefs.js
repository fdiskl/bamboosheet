// Settings of the person that belong to the page, not to a file: kept in the browser.
const get = (k) => { try { return localStorage.getItem('bamboosheet.' + k); } catch { return null; } };
const put = (k, v) => { try { if (v == null) localStorage.removeItem('bamboosheet.' + k); else localStorage.setItem('bamboosheet.' + k, v); } catch { /* storage blocked: only for this visit */ } };

// "Show code names": the pandas names beside menu entries and in the title of a window. Off: the words say what it does; the tip always has the name.
let codeNamesOn = get('codenames') === 'on';
export const codeNames = () => codeNamesOn;
export function setCodeNames(on) { codeNamesOn = !!on; put('codenames', on ? 'on' : null); document.dispatchEvent(new CustomEvent('prefs')); }
