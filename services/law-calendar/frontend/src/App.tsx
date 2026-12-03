import { useEffect } from 'react'
import LawCalendarPage from './law-calendar/LawCalendarPage'
import './erp/erp.css'

/** Keep legacy ERP bookmarks usable while its public entry is retired. */
export default function App() {
  useEffect(() => {
    function follow() {
      if (window.location.hash === '#erp')
        window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search)
    }
    follow()
    window.addEventListener('hashchange', follow)
    return () => window.removeEventListener('hashchange', follow)
  }, [])

  return <>
    <nav className="app-tabs" role="tablist" aria-label="화면 선택">
      <button type="button" role="tab" id="tab-calendar" aria-selected="true" aria-controls="panel-calendar">법령 캘린더</button>
    </nav>
    <div role="tabpanel" id="panel-calendar" aria-labelledby="tab-calendar">
      <LawCalendarPage />
    </div>
  </>
}
