"use client";

import { useCallback, useEffect, useRef, useState } from "react";

type Job = { id: string; filename: string; status: string; error: string | null; selected_part?: string | null; schema: { "x-execution-mode"?: string; properties: Record<string, { description?: string; type: string | string[] }> } };
type Source = { page: number; quote: string; context?: string | null; part?: string | null };
type CandidateOption = { id: string; value: number | string; raw: { source: Source | null } };
type Field = { value: number | string | null; unit: string | null; raw: { source: Source | null } | null; candidate_id?: string | null; candidates?: CandidateOption[]; issues: string[]; reviewed?: boolean };
type VisionSuggestion = { field: string; value: number | string; unit: string | null; quote: string | null; part: string | null; page: number; model: string; reason: string };
type Routing = { mode: string; vision_model: string | null; vision_requests: number; vision_cache_hits: number; vision_cost_usd: number | null; vision_suggestions: VisionSuggestion[] };
type Result = { revision: number; fields: Record<string, Field>; pages: number; pages_processed?: number; pages_truncated?: boolean; requested_part?: string | null; detected_parts?: string[]; requires_part_selection?: boolean; variant_selection_unverified?: boolean; requested_part_found?: boolean; warnings?: { page: number; route: string; error: string }[]; routing?: Routing };

async function request(path: string, options?: RequestInit) {
  const response = await fetch("/api/" + path, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "Request failed.");
  }
  return response.json();
}

export default function Home() {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const selectedRef = useRef<string | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [latestRevision, setLatestRevision] = useState(0);
  const [page, setPage] = useState(1);
  const [template, setTemplate] = useState("motor");
  const [executionMode, setExecutionMode] = useState("minimum_cost");
  const [partNumber, setPartNumber] = useState("");
  const [reviewPart, setReviewPart] = useState("");
  const [schema, setSchema] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [candidateIds, setCandidateIds] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const current = jobs.find(job => job.id === selected);

  const refresh = useCallback(async () => {
    try {
      const list: Job[] = await request("documents");
      setJobs(list);
    } catch (e) { setError(String(e)); }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(refresh, jobs.some(job => job.status === "queued" || job.status === "running") ? 300 : 5000);
    return () => clearInterval(timer);
  }, [refresh, jobs.some(job => job.status === "queued" || job.status === "running")]);

  useEffect(() => {
    if (!selected || current?.status !== "completed") return;
    let active = true;
    request("documents/" + selected + "/result").then(data => {
      if (active) { setResult(data); setLatestRevision(data.revision); }
    }).catch(e => { if (active) setError(String(e)); });
    return () => { active = false; };
  }, [selected, current?.status]);

  function selectJob(id: string) {
    selectedRef.current = id;
    setSelected(id);
    setResult(null);
    setLatestRevision(0);
    setEdits({});
    setCandidateIds({});
    setReviewPart(jobs.find(job => job.id === id)?.selected_part || "");
    setPage(1);
    setError("");
  }

  async function showRevision(number: number) {
    if (!selected) return;
    const id = selected;
    setBusy(true);
    setError("");
    try {
      const data: Result = await request(`documents/${id}/revisions/${number}`);
      if (selectedRef.current === id) { setResult(data); setEdits({}); setCandidateIds({}); }
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  async function upload(event: React.FormEvent) {
    event.preventDefault();
    if (!files.length) return;
    setBusy(true);
    setError("");
    try {
      if (schema.trim()) {
        JSON.parse(schema);
      }
      const submitted: Job[] = [];
      const failed: File[] = [];
      const errors: string[] = [];
      for (const file of files) {
        try {
          const body = new FormData();
          body.append("file", file);
          body.append("template_name", template);
          body.append("execution_mode", executionMode);
          if (partNumber.trim()) body.append("selected_part", partNumber.trim());
          if (schema.trim()) body.append("custom_schema", schema);
          submitted.push(await request("documents", { method: "POST", body }));
        } catch (e) {
          failed.push(file);
          errors.push(`${file.name}: ${String(e)}`);
        }
      }
      setJobs(previous => [...submitted, ...previous]);
      if (submitted.length) selectJob(submitted[0].id);
      setFiles(failed);
      if (fileInput.current) fileInput.current.value = "";
      if (errors.length) setError(errors.join("; "));
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  async function save() {
    if (!selected || !result) return;
    const id = selected;
    setBusy(true);
    setError("");
    try {
      const values: Record<string, number | string | null> = {};
      for (const [name, value] of Object.entries(edits)) {
        const type = current?.schema.properties[name]?.type;
        const numeric = type === "number" || (Array.isArray(type) && type.includes("number"));
        if (numeric && value.trim() && !Number.isFinite(Number(value))) throw new Error("Invalid number for " + name);
        values[name] = value.trim() === "" ? null : numeric ? Number(value) : value;
      }
      const updated = await request("documents/" + id + "/corrections", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: result.revision, values, candidate_ids: candidateIds }),
      });
      if (selectedRef.current === id) {
        setResult(updated);
        setLatestRevision(updated.revision);
        setEdits({});
        setCandidateIds({});
      }
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  async function retry(id: string) {
    setBusy(true);
    setError("");
    try {
      await request("documents/" + id + "/retry", { method: "POST" });
      await refresh();
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  async function reprocessPart() {
    if (!selected) return;
    const id = selected;
    setBusy(true);
    setError("");
    try {
      const job: Job = await request("documents/" + id + "/part", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ selected_part: reviewPart.trim() || null }),
      });
      setJobs(previous => previous.map(item => item.id === id ? job : item));
      setResult(null);
      setLatestRevision(0);
      setEdits({});
      setCandidateIds({});
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  const completedIds = jobs.filter(job => job.status === "completed").slice(0, 100).map(job => job.id);
  const batchQuery = new URLSearchParams();
  completedIds.forEach(id => batchQuery.append("ids", id));

  return <main>
    <header><div><span className="eyebrow">ENGINEERING DOCUMENTS</span><h1>Datasheet Parser</h1></div><span className="local">Local workspace</span></header>
    {error && <p role="alert" className="error">{error}</p>}
    <section className="panel">
      <h2>Upload datasheets</h2>
      <form onSubmit={upload}>
        <input ref={fileInput} type="file" accept=".pdf,.png,.jpg,.jpeg" multiple onChange={e => setFiles(Array.from(e.target.files || []))} />
        {!!files.length && <small>{files.length} file(s): {files.map(file => file.name).join(", ")}</small>}
        <select value={template} onChange={e => setTemplate(e.target.value)}>
          <option value="motor">Motor</option><option value="actuator">Actuator</option><option value="sensor">Sensor</option>
        </select>
        <label>Extraction mode
          <select value={executionMode} onChange={e => setExecutionMode(e.target.value)}>
            <option value="minimum_cost">Minimum cost · local only</option>
            <option value="minimum_latency">Minimum latency · one OpenRouter page</option>
            <option value="balanced">Balanced · selective OpenRouter fallback</option>
            <option value="maximum_accuracy">Maximum accuracy · up to five OpenRouter pages</option>
          </select>
        </label>
        {executionMode !== "minimum_cost" && <small>Relevant page images may be sent to OpenRouter for vision extraction.</small>}
        <label>Part number (optional, applies to each selected file)
          <input value={partNumber} onChange={e => setPartNumber(e.target.value)} placeholder="For example, 110BLF" maxLength={100} />
        </label>
        <button disabled={busy || !files.length}>Process batch</button>
        <details><summary>Custom JSON schema</summary><textarea value={schema} onChange={e => setSchema(e.target.value)} placeholder='{"type":"object","properties":{...}}' /></details>
      </form>
    </section>
    <section className="panel">
      <h2>Documents</h2>
      {!!completedIds.length && <a href={"/api/batch/export?" + batchQuery.toString()} download="datasheet-parser-batch.csv">
        Export completed documents as CSV
      </a>}
      {jobs.length === 0 && <p>No documents yet.</p>}
      <div className="jobs">{jobs.map(job => <button className={selected === job.id ? "selected" : "secondary"} key={job.id} onClick={() => selectJob(job.id)}>
        {job.filename} <small>{job.status}</small>
      </button>)}</div>
    </section>
    {current && <section className="panel">
      <h2>{current.filename}</h2>
      {current.selected_part && <p>Requested part: <strong>{current.selected_part}</strong></p>}
      {current.status !== "completed" && <p>{current.status}{current.error ? " — " + current.error : ""}</p>}
      {current.status === "failed" && <button disabled={busy} onClick={() => void retry(current.id)}>Retry document</button>}
      {result && <>
        {!!result.detected_parts?.length && <label>Detected part or winding
          <select aria-label="Detected part or winding" value={result.detected_parts.includes(reviewPart) ? reviewPart : ""} disabled={busy || result.revision !== latestRevision} onChange={e => setReviewPart(e.target.value)}>
            <option value="">Select a detected part or winding</option>
            {result.detected_parts.map(part => <option key={part} value={part}>{part}</option>)}
          </select>
        </label>}
        <label>Part number for this document
          <input list="detected-part-options" value={reviewPart} disabled={busy || result.revision !== latestRevision} onChange={e => setReviewPart(e.target.value)} placeholder="Select or enter the exact model" />
          <datalist id="detected-part-options">{result.detected_parts?.map(part => <option key={part} value={part} />)}</datalist>
        </label>
        <button disabled={busy || (reviewPart.trim() || "") === (current.selected_part || "")} onClick={() => void reprocessPart()}>Reprocess for this part</button>
        {!!result.warnings?.length && <p className="warning">Some extraction routes failed. Review the affected pages: {result.warnings.map(w => `Page ${w.page} (${w.route})`).join(", ")}</p>}
        {result.pages_truncated && <p className="warning">Extraction covered the first {result.pages_processed} of {result.pages} pages. The full document remains available for review.</p>}
        {result.routing && <p className="route-summary">Mode: {result.routing.mode.replaceAll("_", " ")} · Vision requests: {result.routing.vision_requests}{result.routing.vision_cache_hits ? ` · Reused: ${result.routing.vision_cache_hits}` : ""}{result.routing.vision_model ? ` · ${result.routing.vision_model}` : ""}{result.routing.vision_cost_usd !== null ? ` · $${result.routing.vision_cost_usd.toFixed(6)}` : ""}</p>}
        {!!result.routing?.vision_suggestions.length && <div className="field"><strong>Unverified vision suggestions</strong><small>Review the page evidence before saving a suggestion.</small>{result.routing.vision_suggestions.map((suggestion, index) => <button type="button" className="citation" key={`${suggestion.field}-${suggestion.page}-${index}`} disabled={result.revision !== latestRevision} onClick={() => {
          setEdits(old => ({ ...old, [suggestion.field]: String(suggestion.value) }));
          setCandidateIds(old => { const next = { ...old }; delete next[suggestion.field]; return next; });
          setPage(suggestion.page);
        }}>Use unverified suggestion · {current.schema.properties[suggestion.field]?.description || suggestion.field}: {suggestion.value} {suggestion.unit || ""} · Page {suggestion.page} · {suggestion.part || "part not identified"} · {suggestion.quote || "No quote returned"}</button>)}</div>}
        {result.requested_part && result.requested_part_found === false && <p className="warning">The requested part was not found in this PDF. Check the part number and re-upload if needed.</p>}
        {result.requires_part_selection && <p className="warning">This PDF has variant specifications. Choose an exact model before using values from those table rows.</p>}
        {result.variant_selection_unverified && <p className="warning">The selected model could not be tied to the variant table columns. Values from those rows remain unaccepted until their column is verified.</p>}
        <div className="toolbar">
          <label>Revision <select value={result.revision} disabled={busy} onChange={e => void showRevision(Number(e.target.value))}>
            {Array.from({ length: latestRevision }, (_, i) => latestRevision - i).map(n => <option key={n} value={n}>{n}{n === latestRevision ? " (latest)" : ""}</option>)}
          </select></label>
          <a href={"/api/documents/" + current.id + "/export?format=json"}>Latest JSON</a>
          <a href={"/api/documents/" + current.id + "/export?format=csv"}>Latest CSV</a>
          {result.revision === latestRevision && <button disabled={busy || !Object.keys(edits).length} onClick={save}>Save corrections</button>}
        </div>
        <div className="review">
          <div>
            <div className="toolbar">
              <button className="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
              <span>Page {page} of {result.pages}</span>
              <button className="secondary" disabled={page >= result.pages} onClick={() => setPage(page + 1)}>Next</button>
            </div>
            {/* The preview is served by the local API. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img className="preview" src={"/api/documents/" + current.id + "/pages/" + page} alt={"Document page " + page} />
          </div>
          <div className="fields">{Object.entries(result.fields).map(([name, field]) => <div className="field" key={name}>
            <label>{current.schema.properties[name]?.description || name}
              <div className="inputrow"><input disabled={result.revision !== latestRevision} value={edits[name] ?? String(field.value ?? "")} onChange={e => {
                setEdits(old => ({ ...old, [name]: e.target.value }));
                setCandidateIds(old => { const next = { ...old }; delete next[name]; return next; });
              }} /><span>{field.unit}</span></div>
            </label>
            {field.raw?.source && <button className="citation" onClick={() => setPage(field.raw!.source!.page)}>Page {field.raw.source.page} · {field.raw.source.part} {field.raw.source.context} {field.raw.source.quote}</button>}
            {field.candidates?.map(option => <button className="citation" key={option.id} disabled={result.revision !== latestRevision} onClick={() => {
              setEdits(old => ({ ...old, [name]: String(option.value) }));
              setCandidateIds(old => ({ ...old, [name]: option.id }));
              if (option.raw.source) setPage(option.raw.source.page);
            }}>{field.candidate_id === option.id || candidateIds[name] === option.id ? "Selected " : "Use "}{option.value} {field.unit} · {option.raw.source?.part ? option.raw.source.part + " · " : ""}Page {option.raw.source?.page} · {option.raw.source?.context} {option.raw.source?.quote}</button>)}
            {field.reviewed && <small>Reviewed manually</small>}
            {field.issues.map(issue => <small className="warning" key={issue}>{issue}</small>)}
          </div>)}</div>
        </div>
      </>}
    </section>}
  </main>;
}
