import { useCallback, useEffect, useMemo, useState } from "react";

const apiBaseUrl = (import.meta.env.VITE_API_URL || "").trim().replace(/\/+$/, "").replace(/\/api$/, "");
const apiUrl = (path) => `${apiBaseUrl}/api${path}`;

async function api(path, options) {
  const res = await fetch(apiUrl(path), options);
  if (!res.ok) throw new Error((await res.text()) || res.statusText);
  return res.headers.get("content-type")?.includes("json") ? res.json() : res.text();
}
function usePoll(load, ms = 5000) {
  const [data, setData] = useState(null), [error, setError] = useState("");
  useEffect(() => { let live = true; const tick = async () => { try { const next = await load(); if (live) { setData(next); setError(""); } } catch (e) { if (live) setError(e.message); } }; tick(); const timer = setInterval(tick, ms); return () => { live = false; clearInterval(timer); }; }, [load, ms]);
  return [data, error];
}
const label = (s) => s.replaceAll("_", " ");
const active = new Set(["queued", "running", "paused"]);
const isInternalFile = (path) => {
  const parts = path.split("/");
  const name = parts[parts.length - 1];
  return parts.includes("tests") || name.startsWith("test_") || name === "conftest.py" || name === "requirements.txt" || name === "__init__.py" || name === "package.json" || name === "package-lock.json" || name.startsWith("vite.config.");
};
function ModelFleet() {
  const loadModels = useCallback(() => api("/models"), []);
  const [models] = usePoll(loadModels, 30000), ready = models?.filter((m) => m.configured) || [];
  return <section className="fleet"><div className="section-title"><span>Model fleet</span><em>{ready.length} online</em></div><p className="hint">Free routing has 25+ live choices when OpenRouter is configured.</p><div className="model-list">{models?.map((m) => <div className={`model ${m.configured ? "" : "off"}`} key={m.id}><div><span className="dot" /><b>{m.id}</b><small>{m.configured ? `${m.used_today}/${m.rpd}` : "key needed"}</small></div><meter min="0" max={m.rpd} value={m.used_today} />{m.reason && <small className="warn">{m.reason} · {m.cooldown_seconds}s</small>}</div>)}</div></section>;
}
function ProjectNav({ projects, selected, choose, onDelete }) { return <section className="project-nav"><div className="section-title"><span>Runs</span><em>{projects?.filter((p) => active.has(p.status)).length || 0} active</em></div>{projects?.length ? projects.map((p) => <div key={p.id} className={`project-row ${p.id === selected ? "active" : ""}`}><button className="project" onClick={() => choose(p.id)}><span><i className={`status ${p.status}`} />{p.description.slice(0, 44)}</span><small>{label(p.stage)}</small></button><button type="button" className="project-delete" title="Delete project" disabled={p.status === "running"} onClick={(e) => { e.stopPropagation(); onDelete(p); }}>×</button></div>) : <p className="hint">Your agent runs will appear here.</p>}</section>; }
function Timeline({ events, history, memory }) { return <section className="timeline"><div className="section-title"><span>Agent activity</span><em>live</em></div><ol>{[...(events || [])].reverse().map((e) => <li key={e.id} className={e.kind}><time>{new Date(e.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time><span className="event-kind">{e.kind}</span><span>{e.message}</span></li>)}</ol><div className="history"><div className="section-title"><span>Workspace history</span><em>{memory?.enabled ? "semantic memory on" : "chat history"}</em></div>{history?.length ? history.map((m) => <div className="history-row" key={m.id}><span>{m.role}</span><p>{m.content}</p></div>) : <p className="hint">The project brief and edit requests are saved here.</p>}</div></section>; }
function Workspace({ id, onDelete }) {
  const load = useCallback(() => api(`/projects/${id}`), [id]); const [p, setP] = useState(null), [polled, error] = usePoll(load, 5000); const current = p || polled; const [file, setFile] = useState(null), [tab, setTab] = useState("activity"), [edit, setEdit] = useState(""), [editError, setEditError] = useState(""), [sending, setSending] = useState(false), [resuming, setResuming] = useState(false), [copied, setCopied] = useState(false);
  useEffect(() => { if (polled) setP(polled); }, [polled]);
  if (!current) return <main className="empty">{error || "Connecting to agent workspace…"}</main>;
  const percent = current.total_files ? Math.round((current.done_files / current.total_files) * 100) : 0, canResume = ["failed", "paused", "needs_attention", "completed_unverified"].includes(current.status);
  const visibleFiles = current.files.filter((f) => !isInternalFile(f));
  const groupedFiles = (() => {
    const groups = new Map();
    for (const path of visibleFiles) {
      const slash = path.indexOf("/");
      const folder = slash === -1 ? "root" : path.slice(0, slash) + "/";
      if (!groups.has(folder)) groups.set(folder, []);
      groups.get(folder).push({ path, name: slash === -1 ? path : path.slice(slash + 1) });
    }
    return [...groups.entries()];
  })();
  const openFile = async (path) => { try { const text = await api(`/projects/${id}/file?path=${encodeURIComponent(path)}`); setFile({ path, text }); setTab("code"); setCopied(false); } catch (err) { setEditError(err.message); } };
  const copyCode = async () => { if (!file) return; try { await navigator.clipboard.writeText(file.text); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch {} };
  const resumeRun = async () => { setResuming(true); try { await api(`/projects/${id}/resume`, { method: "POST" }); setP(await load()); setEditError(""); } catch (err) { setEditError(err.message); } finally { setResuming(false); } };
  const sendEdit = async (e) => { e.preventDefault(); if (!edit.trim()) return; setSending(true); try { await api(`/projects/${id}/messages`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: edit }) }); setEdit(""); setEditError(""); setP(await load()); } catch (err) { setEditError(err.message); } finally { setSending(false); } };
  return <main className="workspace"><header className="run-header"><div><div className="eyebrow">{label(current.stage)}</div><h2>{current.description}</h2><p>{current.plan || "The planner is preparing the implementation contract."}</p></div><div className="run-actions"><span className={`pill ${current.status}`}>{label(current.status)}</span>{canResume && <button disabled={resuming} onClick={resumeRun}>{resuming ? "Resuming…" : "Resume run"}</button>}{current.files.length > 0 && <a href={apiUrl(`/projects/${id}/download`)}>Download .zip</a>}<button type="button" className="danger-btn" disabled={current.status === "running"} onClick={() => onDelete(current)}>Delete</button></div></header><section className="progress-card"><div><span>Build progress</span><b>{current.done_files}/{current.total_files || "–"} files</b></div><progress max={Math.max(1, current.total_files)} value={current.done_files} /><small>{percent}% checkpointed · work survives restarts and quota pauses</small></section><section className="handoff"><div><span className="eyebrow">PROJECT HANDOFF</span><h3>About this project</h3><p>{current.handoff?.about}</p><div className="stack">{current.handoff?.stack?.map((item) => <span key={item}>{item}</span>)}</div></div><div><span className="eyebrow">HOW TO RUN</span><pre>{current.handoff?.run?.join("\n") || "Build files are still being generated."}</pre></div></section><div className="work-grid"><section className="files-panel"><div className="section-title"><span>Workspace</span><em>{visibleFiles.length} files</em></div>{current.files.length > 0 && <a className="download-zip-btn" href={apiUrl(`/projects/${id}/download`)} download={`project-${id}.zip`}>Download .zip</a>}<div className="file-list">{groupedFiles.length ? groupedFiles.map(([folder, items]) => <div className="file-group" key={folder}><div className="folder-label">{folder}</div>{items.map((item) => <button className={file?.path === item.path ? "selected" : ""} key={item.path} onClick={() => openFile(item.path)}>{item.name}</button>)}</div>) : <p className="hint">Files appear as agents checkpoint them.</p>}</div></section><section className="output-panel"><div className="tabs"><button className={tab === "activity" ? "selected" : ""} onClick={() => setTab("activity")}>Activity</button><button className={tab === "code" ? "selected" : ""} onClick={() => setTab("code")}>Code</button><button className={tab === "preview" ? "selected" : ""} onClick={() => setTab("preview")}>Live preview</button>{current.preview_available && <a className="preview-link" href={apiUrl(`/projects/${id}/preview`)} target="_blank" rel="noreferrer">Open ↗</a>}</div>{tab === "activity" ? <Timeline events={current.events} history={current.history} memory={current.memory} /> : tab === "code" ? <div className="code">{file ? <><div className="code-head"><div className="code-name">{file.path}</div><button type="button" className="copy-btn" onClick={copyCode}>{copied ? "Copied" : "Copy"}</button></div><pre>{file.text}</pre></> : <p className="hint">Choose a file from the workspace.</p>}</div> : <div className="preview">{current.preview_available ? <iframe title="Generated app preview" sandbox="allow-scripts allow-forms" src={apiUrl(`/projects/${id}/preview`)} /> : <div><b>Preview not ready yet</b><p>The generated frontend becomes available here after its build or static files are ready.</p></div>}</div>}<form className="edit-composer" onSubmit={sendEdit}><label htmlFor="edit">Ask the agent to edit this project</label><div><input id="edit" value={edit} onChange={(e) => setEdit(e.target.value)} placeholder="e.g. Add a dark mode switch and test it" disabled={current.status === "running" || current.status === "queued"} /><button disabled={sending || !edit.trim() || current.status === "running" || current.status === "queued"}>{sending ? "Queuing…" : "Send edit"}</button></div>{editError && <small>{editError}</small>}<p>Edits run against the current files, then build and tests run again.</p></form></section></div></main>;
}
export default function App() {
  const loadProjects = useCallback(() => api("/projects"), []);
  const [polledProjects, error] = usePoll(loadProjects, 10000);
  const [projects, setProjects] = useState(null);
  useEffect(() => { if (polledProjects) setProjects(polledProjects); }, [polledProjects]);
  const [selected, setSelected] = useState(() => { const saved = Number(localStorage.getItem("devrelay_selected_project")); return Number.isFinite(saved) && saved > 0 ? saved : null; });
  const chooseProject = useCallback((pid) => { setSelected(pid); if (pid) localStorage.setItem("devrelay_selected_project", String(pid)); else localStorage.removeItem("devrelay_selected_project"); }, []);
  const [description, setDescription] = useState(""), [submitError, setSubmitError] = useState(""), [submitting, setSubmitting] = useState(false);
  const defaultSelection = useMemo(() => (projects?.some((p) => p.id === selected) ? selected : projects?.[0]?.id ?? null), [selected, projects]);
  const submit = async (e) => { e.preventDefault(); if (submitting) return; setSubmitting(true); try { const created = await api("/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ description }) }); chooseProject(created.id); setProjects((prev) => [created, ...(prev || [])]); setDescription(""); setSubmitError(""); } catch (err) { setSubmitError(err.message); } finally { setSubmitting(false); } };
  const deleteProject = async (proj) => {
    if (!window.confirm(`Delete "${proj.description.slice(0, 60)}"? This removes its files and history.`)) return;
    try {
      await api(`/projects/${proj.id}`, { method: "DELETE" });
      setProjects((prev) => {
        const next = (prev || []).filter((item) => item.id !== proj.id);
        if (defaultSelection === proj.id) chooseProject(next[0]?.id ?? null);
        return next;
      });
    } catch (err) { setSubmitError(err.message); }
  };
  const onKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      e.currentTarget.form?.requestSubmit();
    }
  };
  return <div className="shell"><aside><div className="brand"><span>&lt;/&gt;</span><div><h1>Akash</h1><p>your software team</p></div></div><form className="composer" onSubmit={submit}><label htmlFor="desc">What would you like to build?</label><textarea id="desc" rows="5" minLength="10" required value={description} onChange={(e) => setDescription(e.target.value)} onKeyDown={onKeyDown} placeholder="Describe what you want to build…" /><div className="composer-footer"><span>Enter to run · Shift+Enter newline</span><button className="primary" disabled={submitting}>{submitting ? "Starting…" : "Start build"} <span>↑</span></button></div>{submitError && <p className="form-error">{submitError}</p>}</form><ProjectNav projects={projects} selected={defaultSelection} choose={chooseProject} onDelete={deleteProject} />{error && <p className="form-error">Backend unreachable</p>}<ModelFleet /></aside>{defaultSelection ? <Workspace key={defaultSelection} id={defaultSelection} onDelete={deleteProject} /> : <main className="empty"><div className="welcome"><span className="hero-mark">✦</span><p className="eyebrow">AGENT WORKSPACE</p><h2>Turn a clear brief into working software.</h2><p>Akash delegates planning, implementation, testing, and review across the model fleet. You can follow every decision as it happens.</p><div className="welcome-stages"><span>01 Plan</span><span>02 Build</span><span>03 Verify</span><span>04 Review</span></div></div></main>}</div>;
}
