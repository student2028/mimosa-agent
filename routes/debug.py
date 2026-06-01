"""
Debug pages — Cascade debug viewer and Memory management WebUI.

Extracted from server.py to keep the main file lean.
"""

import html as _html

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

router = APIRouter(tags=["debug"])


def _get_session_manager():
    from cortex.state.session import get_session_manager
    return get_session_manager()


# ── Cascade Debug Pages ──

@router.get("/debug/cascades", response_class=HTMLResponse)
async def debug_cascades_list():
    sm = _get_session_manager()
    sessions = sm.list_sessions()
    
    html = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Active Cascades - Debug</title>
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; padding: 20px; background: #fafafa; }
            h1 { color: #333; }
            .card { background: white; padding: 15px; margin-bottom: 10px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border-left: 4px solid #2563eb; }
            .card a { text-decoration: none; color: #2563eb; font-weight: bold; font-size: 1.1em; }
            .card a:hover { text-decoration: underline; }
            .meta { font-size: 0.9em; color: #666; margin-top: 8px; }
            .tag { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.8em; background: #e0e7ff; color: #3730a3; margin-right: 5px; }
        </style>
    </head>
    <body>
        <h1>Active Cascades</h1>
    """
    
    if not sessions:
        html += "<p>No active sessions found.</p>"
    
    for s in sessions:
        esc = {k: _html.escape(str(v)) for k, v in s.items()}
        html += f"""
        <div class="card">
            <a href="/debug/cascade/{esc['cascade_id']}">Cascade: {esc['cascade_id']}</a>
            <div class="meta">
                <span class="tag">{esc['state']}</span>
                <span class="tag">{esc.get('mode', '')}</span>
                <span class="tag">{esc.get('model', '')}</span>
                Turns: {esc.get('turn_count', '0')} | Idle: {esc.get('idle_seconds', '0')}s
            </div>
        </div>
        """
        
    html += "</body></html>"
    return HTMLResponse(html)

@router.get("/debug/cascade/{cascade_id}/data")
async def debug_cascade_data(cascade_id: str):
    sm = _get_session_manager()
    session = sm.get_session(cascade_id)
    if not session:
        return JSONResponse({"error": "not found"}, status_code=404)
        
    data = session.to_summary()
    data["steps"] = []
    
    if session.executor and session.executor.trajectory:
        traj = session.executor.trajectory
        data["steps"] = [step.to_dict() for step in traj.steps]
        data["stats"] = traj.stats.to_dict()
    else:
        data["stats"] = {}
        
    return data

@router.get("/debug/cascade/{cascade_id}", response_class=HTMLResponse)
async def debug_cascade_view(cascade_id: str):
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Cascade Debug: {cascade_id}</title>
        <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.7.0/styles/github-dark.min.css">
        <script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.7.0/highlight.min.js"></script>
        <style>
            :root {{
                --bg: #0f172a;
                --text: #e2e8f0;
                --card-bg: #1e293b;
                --border: #334155;
                --primary: #3b82f6;
                --success: #10b981;
                --error: #ef4444;
                --warning: #f59e0b;
                --user: #8b5cf6;
            }}
            body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: var(--bg); color: var(--text); padding: 20px; margin: 0; }}
            h1 {{ border-bottom: 1px solid var(--border); padding-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }}
            .header-meta {{ font-size: 0.5em; font-weight: normal; color: #94a3b8; }}
            .timeline {{ display: flex; flex-direction: column; gap: 1rem; max-width: 1200px; margin: 0 auto; }}
            .step {{ background: var(--card-bg); border-radius: 8px; border: 1px solid var(--border); overflow: hidden; }}
            .step-header {{ padding: 12px 16px; display: flex; justify-content: space-between; align-items: center; cursor: pointer; border-bottom: 1px solid transparent; }}
            .step.expanded .step-header {{ border-bottom-color: var(--border); background: rgba(0,0,0,0.1); }}
            
            .step-title {{ font-weight: 600; display: flex; align-items: center; gap: 8px; font-size: 1.1em; }}
            .step-meta {{ font-size: 0.85em; color: #94a3b8; display: flex; gap: 12px; }}
            
            .badge {{ padding: 2px 8px; border-radius: 12px; font-size: 0.75em; font-weight: bold; text-transform: uppercase; }}
            .bg-user {{ background: rgba(139, 92, 246, 0.2); color: #d8b4fe; border: 1px solid #8b5cf6; }}
            .bg-tool {{ background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border: 1px solid #10b981; }}
            .bg-error {{ background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid #ef4444; }}
            .bg-text {{ background: rgba(59, 130, 246, 0.2); color: #93c5fd; border: 1px solid #3b82f6; }}
            
            .step-body {{ padding: 16px; display: none; }}
            .step.expanded .step-body {{ display: block; }}
            
            .data-section {{ margin-bottom: 12px; }}
            .data-title {{ font-size: 0.85em; text-transform: uppercase; letter-spacing: 0.05em; color: #94a3b8; margin-bottom: 4px; }}
            pre {{ background: #0b1120; padding: 12px; border-radius: 6px; overflow-x: auto; margin: 0; border: 1px solid #1e293b; font-size: 0.9em; }}
            code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace; }}
            
            #auto-refresh {{ display: flex; align-items: center; gap: 8px; font-size: 0.9em; }}
            .toggle {{ position: relative; display: inline-block; width: 40px; height: 20px; }}
            .toggle input {{ opacity: 0; width: 0; height: 0; }}
            .slider {{ position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0; background-color: var(--border); transition: .4s; border-radius: 20px; }}
            .slider:before {{ position: absolute; content: ""; height: 16px; width: 16px; left: 2px; bottom: 2px; background-color: white; transition: .4s; border-radius: 50%; }}
            input:checked + .slider {{ background-color: var(--primary); }}
            input:checked + .slider:before {{ transform: translateX(20px); }}
            
            .stats-bar {{ display: flex; gap: 20px; background: var(--card-bg); padding: 12px 20px; border-radius: 8px; border: 1px solid var(--border); margin-bottom: 20px; font-size: 0.9em; max-width: 1200px; margin-left: auto; margin-right: auto; }}
            .stat-item {{ display: flex; flex-direction: column; }}
            .stat-val {{ font-size: 1.2em; font-weight: bold; color: white; }}
        </style>
    </head>
    <body>
        <div style="max-width: 1200px; margin: 0 auto;">
            <h1>
                <span>Cascade Debug</span>
                <span class="header-meta">ID: {cascade_id}</span>
                <label id="auto-refresh">
                    Auto-refresh (1s)
                    <div class="toggle">
                        <input type="checkbox" id="refresh-toggle" checked>
                        <span class="slider"></span>
                    </div>
                </label>
            </h1>
        </div>
        
        <div id="stats-container"></div>
        <div id="timeline" class="timeline">Loading data...</div>

        <script>
            const cascadeId = "{cascade_id}";
            let expandedSteps = new Set();
            let refreshInterval;
            
            function toggleStep(id) {{
                const el = document.getElementById('step-' + id);
                if (el.classList.contains('expanded')) {{
                    el.classList.remove('expanded');
                    expandedSteps.delete(id);
                }} else {{
                    el.classList.add('expanded');
                    expandedSteps.add(id);
                }}
            }}
            
            function getStepConfig(step) {{
                if (step.step_type === "user_input") return {{ icon: "👤", color: "bg-user", label: "User Input" }};
                if (step.step_type === "inform") return {{ icon: "💬", color: "bg-text", label: "LLM Message" }};
                if (step.status === "error") return {{ icon: "❌", color: "bg-error", label: "Tool Error" }};
                return {{ icon: "⚙️", color: "bg-tool", label: "Tool Call" }};
            }}
            
            async function loadData() {{
                try {{
                    const res = await fetch(`/debug/cascade/${{cascadeId}}/data`);
                    if (!res.ok) throw new Error("Cascade not found");
                    const data = await res.json();
                    render(data);
                }} catch (e) {{
                    document.getElementById('timeline').innerHTML = `<div style="color:red">Failed to load data: ${{e.message}}</div>`;
                }}
            }}
            
            function escapeHtml(unsafe) {{
                if (!unsafe) return "";
                return unsafe
                     .replace(/&/g, "&amp;")
                     .replace(/</g, "&lt;")
                     .replace(/>/g, "&gt;");
            }}
            
            function render(data) {{
                // Render Stats
                if (data.stats) {{
                    document.getElementById('stats-container').innerHTML = `
                        <div class="stats-bar">
                            <div class="stat-item"><span class="data-title">State</span><span class="stat-val">${{data.state}}</span></div>
                            <div class="stat-item"><span class="data-title">Total Steps</span><span class="stat-val">${{data.stats.total_steps}}</span></div>
                            <div class="stat-item"><span class="data-title">Tool Calls</span><span class="stat-val">${{data.stats.tool_calls}}</span></div>
                            <div class="stat-item"><span class="data-title">Errors</span><span class="stat-val">${{data.stats.errors}}</span></div>
                            <div class="stat-item"><span class="data-title">Duration</span><span class="stat-val">${{data.stats.total_duration_ms}} ms</span></div>
                            <div class="stat-item"><span class="data-title">Tokens (P/C)</span><span class="stat-val">${{data.stats.prompt_tokens}} / ${{data.stats.completion_tokens}}</span></div>
                        </div>
                    `;
                }}
                
                // Render Timeline
                let html = '';
                for (let i = 0; i < data.steps.length; i++) {{
                    const step = data.steps[i];
                    const cfg = getStepConfig(step);
                    const isExpanded = expandedSteps.has(step.id);
                    const duration = step.duration_ms ? step.duration_ms.toFixed(0) + 'ms' : 'running...';
                    
                    let bodyHtml = '';
                    
                    if (step.tool_call || Object.keys(step.arguments).length > 0) {{
                        bodyHtml += `
                        <div class="data-section">
                            <div class="data-title">Arguments</div>
                            <pre><code class="language-json">${{escapeHtml(JSON.stringify(step.arguments, null, 2))}}</code></pre>
                        </div>`;
                    }}
                    
                    if (step.output) {{
                        const title = step.status === 'error' ? 'Error Output' : 'Output';
                        bodyHtml += `
                        <div class="data-section">
                            <div class="data-title">${{title}}</div>
                            <pre><code class="language-plaintext">${{escapeHtml(step.output)}}</code></pre>
                        </div>`;
                    }}
                    
                    if (!bodyHtml) bodyHtml = '<div style="color:#666; font-style:italic">No payload data</div>';
                    
                    html += `
                    <div class="step ${{isExpanded ? 'expanded' : ''}}" id="step-${{step.id}}">
                        <div class="step-header" onclick="toggleStep('${{step.id}}')">
                            <div class="step-title">
                                ${{cfg.icon}} <span class="badge ${{cfg.color}}">${{cfg.label}}</span> ${{step.step_type}}
                            </div>
                            <div class="step-meta">
                                <span>#${{step.step_number}}</span>
                                <span>${{duration}}</span>
                                <span>${{step.status}}</span>
                            </div>
                        </div>
                        <div class="step-body">
                            ${{bodyHtml}}
                        </div>
                    </div>`;
                }}
                document.getElementById('timeline').innerHTML = html;
                hljs.highlightAll();
            }}
            
            document.getElementById('refresh-toggle').addEventListener('change', (e) => {{
                if (e.target.checked) {{
                    refreshInterval = setInterval(loadData, 1000);
                }} else {{
                    clearInterval(refreshInterval);
                }}
            }});
            
            // Initial load
            loadData();
            refreshInterval = setInterval(loadData, 1000);
        </script>
    </body>
    </html>
    """
    return HTMLResponse(html)


# ── Memory Management WebUI ──

@router.get("/debug/memories", response_class=HTMLResponse)
async def debug_memories_page():
    """Full-featured Memory management WebUI."""
    html = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Memory Manager — Cortex</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#0f1117;--card:#1a1d27;--card-hover:#22263a;--border:#2a2e3d;--primary:#6366f1;--primary-hover:#818cf8;--danger:#ef4444;--danger-hover:#f87171;--success:#22c55e;--text:#e2e8f0;--text-muted:#94a3b8;--text-dim:#64748b;--accent:#a78bfa;--search-bg:#1e2130;--tag-bg:rgba(99,102,241,0.15);--tag-text:#a78bfa;--radius:12px;--shadow:0 4px 24px rgba(0,0,0,0.4)}
body{font-family:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:var(--bg);color:var(--text);min-height:100vh;padding:0}
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
.container{max-width:960px;margin:0 auto;padding:24px 16px}
header{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px;flex-wrap:wrap;gap:12px}
header h1{font-size:1.6em;font-weight:700;background:linear-gradient(135deg,#6366f1,#a78bfa);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.stats{display:flex;gap:16px;flex-wrap:wrap}
.stat{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:8px 14px;font-size:.85em}
.stat b{color:var(--accent)}
.tabs{display:flex;gap:4px;margin-bottom:16px;background:var(--card);border-radius:var(--radius);padding:4px;border:1px solid var(--border)}
.tab{flex:1;padding:10px 16px;text-align:center;border-radius:10px;cursor:pointer;font-size:.9em;font-weight:600;transition:all .2s;color:var(--text-muted)}
.tab:hover{color:var(--text)}
.tab.active{background:var(--primary);color:#fff}
.tab-panel{display:none}.tab-panel.active{display:block}
.toolbar{display:flex;gap:10px;margin-bottom:20px;flex-wrap:wrap}
.search-box{flex:1;min-width:200px;position:relative}
.search-box input{width:100%;padding:12px 16px 12px 42px;border-radius:var(--radius);border:1px solid var(--border);background:var(--search-bg);color:var(--text);font-size:.95em;outline:none;transition:border-color .2s}
.search-box input:focus{border-color:var(--primary)}
.search-box::before{content:'🔍';position:absolute;left:14px;top:50%;transform:translateY(-50%);font-size:1em}
.btn{padding:10px 18px;border-radius:var(--radius);border:none;cursor:pointer;font-size:.9em;font-weight:600;transition:all .2s;display:inline-flex;align-items:center;gap:6px}
.btn-primary{background:var(--primary);color:#fff}.btn-primary:hover{background:var(--primary-hover);transform:translateY(-1px)}
.btn-danger{background:transparent;border:1px solid var(--danger);color:var(--danger)}.btn-danger:hover{background:var(--danger);color:#fff}
.btn-ghost{background:transparent;border:1px solid var(--border);color:var(--text-muted)}.btn-ghost:hover{border-color:var(--primary);color:var(--text)}
.btn:disabled{opacity:.5;cursor:not-allowed;transform:none}
.memory-list{display:flex;flex-direction:column;gap:10px}
.memory-card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:16px;transition:all .2s;position:relative}
.memory-card:hover{background:var(--card-hover);border-color:var(--primary);box-shadow:var(--shadow)}
.memory-card .head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;margin-bottom:8px}
.memory-card .id{font-family:'JetBrains Mono',monospace;font-size:.75em;color:var(--text-dim);word-break:break-all}
.memory-card .content{font-size:.92em;line-height:1.6;color:var(--text);white-space:pre-wrap;max-height:200px;overflow-y:auto}
.memory-card .meta{margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;font-size:.8em;color:var(--text-dim)}
.tag{display:inline-block;padding:2px 10px;border-radius:20px;background:var(--tag-bg);color:var(--tag-text);font-size:.8em;font-weight:500}
.source-badge{padding:2px 8px;border-radius:6px;font-size:.75em;font-weight:600;text-transform:uppercase}
.source-user{background:rgba(34,197,94,.15);color:#4ade80}
.source-import{background:rgba(251,191,36,.15);color:#fbbf24}
.actions{display:flex;gap:6px}
.actions button{padding:4px 10px;border-radius:6px;border:1px solid var(--border);background:transparent;color:var(--text-muted);cursor:pointer;font-size:.78em;transition:all .15s}
.actions button:hover{border-color:var(--primary);color:var(--text)}
.actions button.del:hover{border-color:var(--danger);color:var(--danger)}
.file-card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:16px;display:flex;align-items:center;justify-content:space-between;gap:16px;transition:all .2s}
.file-card:hover{background:var(--card-hover);border-color:var(--primary);box-shadow:var(--shadow)}
.file-info{flex:1;min-width:0}
.file-name{font-weight:600;font-size:1em;margin-bottom:4px;word-break:break-all}
.file-path{font-size:.75em;color:var(--text-dim);word-break:break-all;margin-bottom:6px}
.file-meta{display:flex;gap:12px;font-size:.8em;color:var(--text-muted);flex-wrap:wrap}
.file-meta span{display:inline-flex;align-items:center;gap:3px}
.modal-overlay{position:fixed;inset:0;background:rgba(0,0,0,.6);backdrop-filter:blur(4px);display:none;z-index:100;align-items:center;justify-content:center}
.modal-overlay.show{display:flex}
.modal{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:28px;width:90%;max-width:560px;box-shadow:0 20px 60px rgba(0,0,0,.5)}
.modal h2{margin-bottom:16px;font-size:1.2em}
.modal textarea,.modal input[type=text]{width:100%;padding:10px 14px;border-radius:8px;border:1px solid var(--border);background:var(--search-bg);color:var(--text);font-size:.9em;outline:none;margin-bottom:12px;font-family:inherit}
.modal textarea{min-height:120px;resize:vertical}
.modal .btn-row{display:flex;gap:8px;justify-content:flex-end;margin-top:8px}
.upload-zone{border:2px dashed var(--border);border-radius:var(--radius);padding:32px;text-align:center;color:var(--text-dim);cursor:pointer;transition:all .2s;margin-bottom:12px}
.upload-zone:hover,.upload-zone.dragover{border-color:var(--primary);color:var(--primary);background:rgba(99,102,241,.05)}
.upload-zone.has-file{border-color:var(--success);color:var(--success)}
.toast{position:fixed;bottom:24px;right:24px;padding:12px 20px;border-radius:10px;font-size:.9em;font-weight:500;z-index:200;animation:slideUp .3s ease;box-shadow:0 8px 32px rgba(0,0,0,.4)}
.toast.success{background:#166534;color:#bbf7d0}.toast.error{background:#991b1b;color:#fecaca}
@keyframes slideUp{from{transform:translateY(20px);opacity:0}to{transform:translateY(0);opacity:1}}
.empty{text-align:center;padding:60px 20px;color:var(--text-dim)}
.empty .icon{font-size:3em;margin-bottom:12px}
.loading{text-align:center;padding:40px;color:var(--text-dim)}
.page-nav{display:flex;justify-content:center;gap:8px;margin-top:16px}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>🧠 Memory Manager</h1>
    <div class="stats" id="stats"></div>
  </header>
  <div class="tabs">
    <div class="tab active" onclick="switchTab('memories')">📝 记忆</div>
    <div class="tab" onclick="switchTab('files')">📂 文件</div>
  </div>

  <!-- Memories Tab -->
  <div class="tab-panel active" id="panel-memories">
    <div class="toolbar">
      <div class="search-box">
        <input type="text" id="searchInput" placeholder="搜索记忆 (语义 + 关键词)..." />
      </div>
      <button class="btn btn-primary" onclick="openImport()">📁 导入</button>
      <button class="btn btn-ghost" onclick="loadAll()">🔄</button>
    </div>
    <div id="memoryList" class="memory-list"><div class="loading">加载中...</div></div>
    <div class="page-nav" id="pageNav"></div>
  </div>

  <!-- Files Tab -->
  <div class="tab-panel" id="panel-files">
    <div class="toolbar">
      <button class="btn btn-primary" onclick="openImport()">📁 导入文件</button>
      <button class="btn btn-ghost" onclick="loadFiles()">🔄 刷新</button>
    </div>
    <div id="fileList" class="memory-list"></div>
  </div>
</div>

<!-- Import Modal -->
<div class="modal-overlay" id="importModal">
  <div class="modal">
    <h2>📁 导入文件到记忆库</h2>
    <div class="upload-zone" id="uploadZone" onclick="document.getElementById('fileInput').click()">
      <div class="icon">📄</div>
      <div>点击或拖拽文件到此处 (.md / .txt)</div>
      <div id="fileName" style="margin-top:8px;font-weight:600"></div>
    </div>
    <input type="file" id="fileInput" accept=".md,.txt,.markdown" style="display:none" />
    <input type="text" id="importTags" placeholder="Tags (逗号分隔, 如: story,欧亨利)" />
    <div class="btn-row">
      <button class="btn btn-ghost" onclick="closeModal('importModal')">取消</button>
      <button class="btn btn-primary" id="importBtn" onclick="doImport()">导入</button>
    </div>
  </div>
</div>

<!-- Edit Modal -->
<div class="modal-overlay" id="editModal">
  <div class="modal">
    <h2>✏️ 编辑记忆</h2>
    <textarea id="editContent"></textarea>
    <input type="text" id="editTags" placeholder="Tags (逗号分隔)" />
    <input type="hidden" id="editId" />
    <div class="btn-row">
      <button class="btn btn-ghost" onclick="closeModal('editModal')">取消</button>
      <button class="btn btn-primary" onclick="doEdit()">保存</button>
    </div>
  </div>
</div>

<!-- Confirm Modal -->
<div class="modal-overlay" id="confirmModal">
  <div class="modal">
    <h2 id="confirmTitle">确认操作</h2>
    <p id="confirmMsg" style="color:var(--text-muted);line-height:1.6;margin-bottom:16px;white-space:pre-wrap"></p>
    <div class="btn-row">
      <button class="btn btn-ghost" onclick="closeModal('confirmModal');_confirmReject&&_confirmReject()">取消</button>
      <button class="btn btn-danger" id="confirmOkBtn" onclick="closeModal('confirmModal');_confirmResolve&&_confirmResolve()">删除</button>
    </div>
  </div>
</div>

<script>
const API = '/v1/memories';
let currentPage = 0;
const PAGE_SIZE = 20;
let searchTimer = null;
let activeTab = 'memories';
let _confirmResolve = null;
let _confirmReject = null;

function customConfirm(msg, title='确认操作') {
  return new Promise((resolve, reject) => {
    _confirmResolve = resolve;
    _confirmReject = reject;
    document.getElementById('confirmTitle').textContent = title;
    document.getElementById('confirmMsg').textContent = msg;
    document.getElementById('confirmModal').classList.add('show');
  });
}

// ── Tabs ──
function switchTab(name) {
  activeTab = name;
  document.querySelectorAll('.tab').forEach((t,i) => t.classList.toggle('active', (i===0&&name==='memories')||(i===1&&name==='files')));
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.getElementById('panel-'+name).classList.add('active');
  if(name==='files') loadFiles();
  else loadAll();
}

// ── Init ──
document.addEventListener('DOMContentLoaded', () => {
  loadStatus(); loadAll();
  const si = document.getElementById('searchInput');
  si.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { if(si.value.trim()) doSearch(si.value.trim()); else loadAll(); }, 400);
  });
  si.addEventListener('keydown', e => { if(e.key==='Escape'){si.value='';loadAll()} });
  const zone = document.getElementById('uploadZone');
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('dragover'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', e => { e.preventDefault(); zone.classList.remove('dragover'); if(e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]); });
  document.getElementById('fileInput').addEventListener('change', e => { if(e.target.files.length) handleFile(e.target.files[0]); });
});

let selectedFile = null;
function handleFile(f) { selectedFile=f; document.getElementById('fileName').textContent=f.name+' ('+(f.size/1024).toFixed(1)+' KB)'; document.getElementById('uploadZone').classList.add('has-file'); }

async function loadStatus() {
  try {
    const r = await fetch(API+'/status'); const d = await r.json();
    document.getElementById('stats').innerHTML = `
      <div class="stat">📊 记忆 <b>${d.chunk_count||0}</b></div>
      <div class="stat">📂 文件 <b>${d.file_count||0}</b></div>
      <div class="stat">🔍 Vec <b>${d.vec_available?'✅':'❌'}</b></div>
      <div class="stat">📝 FTS <b>${d.fts_available?'✅':'❌'}</b></div>`;
  } catch(e) { console.error(e); }
}

// ── Memories ──
async function loadAll() {
  const list = document.getElementById('memoryList');
  list.innerHTML = '<div class="loading">加载中...</div>';
  try {
    const r = await fetch(`${API}?limit=${PAGE_SIZE}&offset=${currentPage*PAGE_SIZE}`);
    const d = await r.json(); renderList(d.data, d.total);
  } catch(e) { list.innerHTML = `<div class="empty"><div class="icon">❌</div>${e.message}</div>`; }
}
async function doSearch(q) {
  const list = document.getElementById('memoryList');
  list.innerHTML = '<div class="loading">搜索中...</div>';
  try {
    const r = await fetch(`${API}/search?q=${encodeURIComponent(q)}&limit=20`);
    const d = await r.json(); renderList(d.data, d.count, true);
  } catch(e) { list.innerHTML = `<div class="empty"><div class="icon">❌</div>${e.message}</div>`; }
}
function renderList(items, total, isSearch=false) {
  const list = document.getElementById('memoryList');
  const nav = document.getElementById('pageNav');
  if(!items||!items.length) { list.innerHTML='<div class="empty"><div class="icon">🗃️</div>暂无记忆</div>'; nav.innerHTML=''; return; }
  list.innerHTML = items.map(m => {
    const tags = (m.tags||[]).map(t=>`<span class="tag">${esc(t)}</span>`).join('');
    const src = m.source||'user';
    const srcCls = src==='import'?'source-import':'source-user';
    const date = new Date((m.created_at||0)*1000).toLocaleString('zh-CN');
    const preview = esc((m.content||'').substring(0,300));
    return `<div class="memory-card"><div class="head"><span class="id">${esc(m.id)}</span><div class="actions"><button onclick="openEdit('${esc(m.id)}')">✏️ 编辑</button><button class="del" onclick="doDelete('${esc(m.id)}')">🗑️ 删除</button></div></div><div class="content">${preview}</div><div class="meta"><span class="source-badge ${srcCls}">${src}</span>${tags}<span>📅 ${date}</span>${m.access_count?`<span>👁️ ${m.access_count}</span>`:''}</div></div>`;
  }).join('');
  if(!isSearch && total > PAGE_SIZE) { const pages=Math.ceil(total/PAGE_SIZE); let b=''; for(let i=0;i<pages;i++) b+=`<button class="btn ${i===currentPage?'btn-primary':'btn-ghost'}" style="padding:6px 12px" onclick="goPage(${i})">${i+1}</button>`; nav.innerHTML=b; } else nav.innerHTML='';
}
function goPage(p) { currentPage=p; loadAll(); }
function esc(s) { const d=document.createElement('div');d.textContent=s||'';return d.innerHTML; }

// ── Files ──
async function loadFiles() {
  const list = document.getElementById('fileList');
  list.innerHTML = '<div class="loading">加载中...</div>';
  try {
    const r = await fetch(API+'/files'); const d = await r.json();
    const files = d.data||[];
    if(!files.length) { list.innerHTML='<div class="empty"><div class="icon">📂</div>暂无已导入文件</div>'; return; }
    list.innerHTML = files.map(f => {
      const sizeKB = (f.size/1024).toFixed(1);
      const date = new Date((f.imported_at||0)*1000).toLocaleString('zh-CN');
      return `<div class="file-card">
        <div class="file-info">
          <div class="file-name">📄 ${esc(f.name)}</div>
          <div class="file-path">${esc(f.path)}</div>
          <div class="file-meta">
            <span>📊 ${f.chunk_count} 个分块</span>
            <span>💾 ${sizeKB} KB</span>
            <span>📅 ${date}</span>
          </div>
        </div>
        <button class="btn btn-danger" onclick="doDeleteFile('${esc(f.path)}', ${f.chunk_count})">🗑️ 删除文件</button>
      </div>`;
    }).join('');
  } catch(e) { list.innerHTML = `<div class="empty"><div class="icon">❌</div>${e.message}</div>`; }
}

async function doDeleteFile(path, chunkCount) {
  try { await customConfirm(`确定删除文件及其 ${chunkCount} 个关联记忆？\n\n${path}`, '🗑️ 删除文件'); } catch { return; }
  try {
    const r = await fetch(API+'/files', {method:'DELETE', headers:{'Content-Type':'application/json'}, body:JSON.stringify({path})});
    const d = await r.json();
    if(d.error) throw new Error(d.error);
    toast(`🗑️ 已删除 ${d.deleted_chunks} 个记忆`, 'success');
    loadStatus(); loadFiles();
  } catch(e) { toast('删除失败: '+e.message, 'error'); }
}

// ── Import ──
function openImport() { selectedFile=null; document.getElementById('fileName').textContent=''; document.getElementById('uploadZone').classList.remove('has-file'); document.getElementById('importTags').value=''; document.getElementById('importModal').classList.add('show'); }
function closeModal(id) { document.getElementById(id).classList.remove('show'); }
async function doImport() {
  if(!selectedFile) { toast('请先选择文件','error'); return; }
  const btn = document.getElementById('importBtn'); btn.disabled=true; btn.textContent='导入中...';
  try {
    const fd = new FormData(); fd.append('file', selectedFile);
    const tags = document.getElementById('importTags').value.trim();
    if(tags) fd.append('tags', tags);
    const r = await fetch(API+'/import', {method:'POST', body:fd});
    const d = await r.json();
    if(d.error) throw new Error(d.error);
    toast(`✅ 导入成功: ${d.chunks} 个分块, ${d.total_chars} 字符`,'success');
    closeModal('importModal'); loadStatus();
    if(activeTab==='files') loadFiles(); else loadAll();
  } catch(e) { toast('导入失败: '+e.message,'error'); }
  finally { btn.disabled=false; btn.textContent='导入'; }
}

// ── Edit ──
async function openEdit(id) {
  try {
    const r = await fetch(`${API}/${id}`); const d = await r.json();
    if(d.error) throw new Error(d.error);
    document.getElementById('editId').value = d.data.id;
    document.getElementById('editContent').value = d.data.content||'';
    document.getElementById('editTags').value = (d.data.tags||[]).join(', ');
    document.getElementById('editModal').classList.add('show');
  } catch(e) { toast('加载失败: '+e.message,'error'); }
}
async function doEdit() {
  const id=document.getElementById('editId').value, content=document.getElementById('editContent').value;
  const tags=document.getElementById('editTags').value.split(',').map(t=>t.trim()).filter(Boolean);
  try {
    const r = await fetch(`${API}/${id}`, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({content,tags})});
    const d = await r.json(); if(d.error) throw new Error(d.error);
    toast('✅ 已保存','success'); closeModal('editModal'); loadAll();
  } catch(e) { toast('保存失败: '+e.message,'error'); }
}
async function doDelete(id) {
  try { await customConfirm('确定删除此条记忆？', '🗑️ 删除记忆'); } catch { return; }
  try { const r=await fetch(`${API}/${id}`,{method:'DELETE'}); const d=await r.json(); if(d.error) throw new Error(d.error); toast('🗑️ 已删除','success'); loadStatus(); loadAll(); } catch(e) { toast('删除失败: '+e.message,'error'); }
}
function toast(msg, type='success') { const t=document.createElement('div'); t.className='toast '+type; t.textContent=msg; document.body.appendChild(t); setTimeout(()=>t.remove(), 3000); }
</script>
</body>
</html>"""
    return HTMLResponse(html)
