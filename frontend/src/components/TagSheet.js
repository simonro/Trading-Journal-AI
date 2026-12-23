/* Tag in bulk: download the trades on screen as a sheet, label them in a spreadsheet, upload it,
   and check every change before anything is saved. The rules live in backend/tag_sheet.py. */
import { useEffect, useRef, useState } from 'react';
import { AlertCircle, Download, Upload } from 'lucide-react';
import { tagSheetApi } from '../api';
import useModalFocus from './useModalFocus';

const FIELD_LABEL = {
  setup: 'Setup', strategy: 'Strategy', source: 'Source', setup_tags: 'Setup tag', execution_tags: 'Execution tag',
  mistake_tags: 'Mistake tag', emotion_tags: 'Emotion tag', outcome_tags: 'Outcome tag',
};
const trades = (n) => `${n.toLocaleString('en-US')} trade${n === 1 ? '' : 's'}`;
const errText = (e) => e?.response?.data?.detail || e?.response?.data?.error || e?.message || 'Something went wrong.';

function Steps({ count, busy, onDownload, onFile }) {
  const input = useRef(null);
  return (
    <ol className="tag-steps">
      <li>
        <h3>Download your trades</h3>
        <p>The sheet holds the trades Trade View is showing now. Change the filters first if you want fewer.</p>
        <button type="button" className="btn btn-secondary" onClick={onDownload} disabled={!!busy || !count}>
          <Download size={16} aria-hidden="true" />
          {busy === 'download' ? 'Downloading...' : count == null ? 'Loading trades...' : `Download ${trades(count)}`}
        </button>
      </li>
      <li>
        <h3>Fill in the labels</h3>
        <p>
          Open it in Google Sheets or Excel and fill in setup, strategy, source or any of the tags columns.
          Put a semicolon between two tags. Leave the other columns as they are, then save as CSV.
        </p>
      </li>
      <li>
        <h3>Upload it</h3>
        <p>You see every change before it is saved. Blank cells change nothing, and tags are added, never removed.</p>
        <input
          ref={input} type="file" accept=".csv,.tsv,.txt" aria-label="Filled-in sheet" tabIndex={-1} style={{ display: 'none' }}
          onChange={(e) => { const f = e.target.files[0]; e.target.value = ''; if (f) onFile(f); }}
        />
        <button type="button" className="btn btn-primary" onClick={() => input.current.click()} disabled={!!busy}>
          <Upload size={16} aria-hidden="true" /> {busy === 'preview' ? 'Checking...' : 'Choose the filled-in sheet'}
        </button>
      </li>
    </ol>
  );
}

function Preview({ plan, fileName }) {
  const summary = useRef(null);
  useEffect(() => { summary.current?.focus(); }, []);
  const { changes, problems, unchanged, replaced, new_names: newNames } = plan;
  const skipped = problems.filter(p => p.row_skipped).length;
  return (
    <>
      <p className="tag-sheet-summary" ref={summary} tabIndex={-1}>
        {changes.length ? `${trades(changes.length)} will change.` : 'Nothing to change.'}
        {unchanged > 0 && ` ${trades(unchanged)} stay${unchanged === 1 ? 's' : ''} the same.`}
        {skipped > 0 && ` ${skipped} row${skipped === 1 ? '' : 's'} will be skipped.`}
      </p>
      <p className="tag-sheet-note">From {fileName}. Nothing is saved yet.</p>

      {replaced > 0 && (
        <div className="notice caution" style={{ marginTop: 12 }}>
          {replaced} label{replaced === 1 ? '' : 's'} you already had will be replaced. They show the old name first below.
        </div>
      )}

      {problems.length > 0 && (
        <>
          <h3 className="tag-sheet-head">Rows with a problem</h3>
          <ul className="tag-sheet-list tag-sheet-scroll" tabIndex={0} aria-label="Rows with a problem" style={{ padding: '8px 12px', maxHeight: 140 }}>
            {problems.map((p, i) => (
              <li key={i}><strong>Line {p.line}{p.ticker ? `, ${p.ticker}` : ''}:</strong> {p.reason}</li>
            ))}
          </ul>
        </>
      )}

      {newNames.length > 0 && (
        <>
          <h3 className="tag-sheet-head">New names, check them for typos</h3>
          <ul className="tag-sheet-list">
            {newNames.map(g => <li key={g.field}><strong>{FIELD_LABEL[g.field]}:</strong> {g.names.join(', ')}</li>)}
          </ul>
        </>
      )}

      {changes.length > 0 && (
        <>
          <h3 className="tag-sheet-head">Changes</h3>
          <div className="tag-sheet-scroll" tabIndex={0} role="region" aria-label="Changes">
            <table>
              <thead><tr><th>Trade</th><th>What changes</th></tr></thead>
              <tbody>
                {changes.map(c => (
                  <tr key={c.trade_id}>
                    <td><strong>{c.ticker}</strong> <span className="num text-muted">{c.date}</span></td>
                    <td>
                      {c.edits.map((e, i) => (
                        <div key={i}>
                          <span className="text-muted">{FIELD_LABEL[e.field]}:</span>{' '}
                          {e.from && <><s className="text-muted">{e.from}</s>{' '}</>}{e.to === 'NONE' ? 'No setup' : e.to}
                        </div>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}

export default function TagSheet({ filters, count, onApplied, onClose }) {
  const [busy, setBusy] = useState(null);     // 'download' | 'preview' | 'apply'
  const [error, setError] = useState(null);
  const [file, setFile] = useState(null);
  const [plan, setPlan] = useState(null);
  const [result, setResult] = useState(null);
  // A save in progress finishes before the dialog can go away.
  const close = () => { if (busy !== 'apply') onClose(); };
  const ref = useModalFocus(close);
  const doneButton = useRef(null);
  useEffect(() => { if (result) doneButton.current?.focus(); }, [result]);

  const run = async (what, job) => {
    setBusy(what);
    setError(null);
    try { await job(); } catch (e) { setError(e); } finally { setBusy(null); }
  };

  const download = () => run('download', async () => {
    const { data } = await tagSheetApi.download(filters);
    const url = URL.createObjectURL(data);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'trades-to-tag.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  const check = (chosen) => run('preview', async () => {
    const { data } = await tagSheetApi.preview(chosen);
    setFile(chosen);
    setPlan(data);
  });
  const apply = () => run('apply', async () => {
    const { data } = await tagSheetApi.apply(file, plan.token);
    setResult(data);
    await onApplied();
  });
  const startOver = () => { setPlan(null); setFile(null); setError(null); ref.current?.focus(); };

  return (
    <div className="modal-overlay" onClick={(e) => { if (e.target === e.currentTarget) close(); }}>
      <div className="modal tag-sheet" role="dialog" aria-modal="true" aria-labelledby="tag-sheet-title" ref={ref} tabIndex={-1}>
        <h2 id="tag-sheet-title" className="section-title">Tag in bulk</h2>

        {result ? (
          <div role="status">
            <p className="tag-sheet-summary">Updated {trades(result.updated)}.</p>
            <p className="tag-sheet-note">
              {result.skipped > 0 && `${result.skipped} row${result.skipped === 1 ? ' was' : 's were'} skipped. `}
              The journal as it was before is saved next to your database, in {result.backup}.
            </p>
          </div>
        ) : plan ? (
          <Preview key={plan.token} plan={plan} fileName={file.name} />
        ) : (
          <Steps count={count} busy={busy} onDownload={download} onFile={check} />
        )}

        {error && (
          <div className="notice neg" role="alert" style={{ marginTop: 12 }}>
            <AlertCircle size={14} style={{ marginRight: 6, verticalAlign: 'middle' }} aria-hidden="true" />{errText(error)}
          </div>
        )}

        <div className="trade-action-buttons">
          {result ? (
            <button type="button" className="btn btn-primary" ref={doneButton} onClick={onClose}>Done</button>
          ) : plan ? (
            <>
              <button type="button" className="btn btn-ghost" onClick={startOver} disabled={!!busy}>Choose another file</button>
              {error?.response?.status === 409 ? (
                <button type="button" className="btn btn-primary" onClick={() => check(file)} disabled={!!busy}>Preview again</button>
              ) : plan.changes.length > 0 && (
                <button type="button" className="btn btn-primary" onClick={apply} disabled={!!busy}>
                  {busy === 'apply' ? 'Updating...' : `Update ${trades(plan.changes.length)}`}
                </button>
              )}
            </>
          ) : (
            <button type="button" className="btn btn-ghost" onClick={close}>Close</button>
          )}
        </div>
      </div>
    </div>
  );
}
