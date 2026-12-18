const csrf = document.body.dataset.csrf;
const role = document.body.dataset.role;
let verifierData = [];
let flagOptions = {};
let activePlan = null;
let lastDetailKey = null;
let lastVerifierId = null;
let files = new Map();
let activeJob = null;
let activeRun = null;
let busyRefresh = false;
let newestLoaded = false;
let currentView = "runs";
let optionsRequest = 0;
const viewDescriptions = {
	runs: ["Runs", "Batches, individual checks, and their results."],
	new: ["New batch", "Configure a model and choose how to verify it."],
	runners: ["Runners", "Connected machines and current capacity."],
	metrics: ["Metrics", "Resource consumption, waiting times and retry statistics."],
	verifiers: ["Verifiers", "Installed tools and built-in tests."],
	access: ["Access", "Accounts, expiration and API keys."],
	integrations: ["API & CI", "Submit and inspect checks from scripts or CI pipelines."],
};

function showView(name, scroll = true) {
	if (!viewDescriptions[name] || (name === "access" && role !== "admin")) name = "runs";
	currentView = name;
	for (const section of document.querySelectorAll("[data-section]")) section.hidden = section.dataset.section !== name;
	for (const button of document.querySelectorAll("[data-nav]")) {
		const active = button.dataset.nav === name;
		button.classList.toggle("navActive", active);
		button.setAttribute("aria-current", active ? "page" : "false");
	}
	document.querySelector("#pageTitle").textContent = viewDescriptions[name][0];
	document.querySelector("#pageDescription").textContent = viewDescriptions[name][1];
	document.querySelector("#quickNew").hidden = name === "new";
	if (name === "access" && role === "admin") window.loadUsers().catch(console.error);
	if (name === "metrics") loadPlatformMetrics().catch(console.error);
	if (name === "verifiers" && role === "admin" && verifierData.length) loadPolicyStatus().catch(showUpdateError);
	if (scroll) window.scrollTo({ top: 0, behavior: "smooth" });
}

for (const button of document.querySelectorAll("[data-nav]")) button.onclick = () => showView(button.dataset.nav);
document.querySelector("#quickNew").onclick = () => showView("new");
showView("runs", false);

async function api(path, options = {}) {
	const headers = { ...(options.headers || {}) };
	if (options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrf;
	if (options.body) headers["Content-Type"] = "application/json";
	const response = await fetch(path, { ...options, headers });
	if (response.status === 401) {
		location.href = "/login";
		throw new Error("Login required");
	}
	const text = await response.text();
	let data;
	try {
		data = text ? JSON.parse(text) : null;
	} catch {
		data = text;
	}
	if (!response.ok) throw new Error(data?.detail || String(data));
	return data;
}

function el(tag, text) {
	const node = document.createElement(tag);
	if (text !== undefined) node.textContent = text;
	return node;
}

function appendCell(row, text) {
	row.appendChild(el("td", text === null || text === undefined ? "-" : String(text)));
}

function progressCell(row, used, total, unit) {
	const td = el("td");
	const bar = el("progress");
	bar.max = total || 1;
	bar.value = used;
	td.append(bar, el("small", `${used} / ${total} ${unit}`));
	row.appendChild(td);
}

function option(select, value, label) {
	const item = el("option", label);
	item.value = value;
	select.appendChild(item);
}

function selectedVerifier() {
	const value = document.querySelector("#verifier").value;
	return verifierData.find((v) => v.name + "@" + v.version === value || (v.is_default && v.name + "@default" === value));
}

function updateTests() {
	const select = document.querySelector("#builtinTest");
	select.replaceChildren();
	for (const test of selectedVerifier()?.tests || []) option(select, test.name, test.label || test.name);
	if (document.querySelector("#sourceType").value === "builtin") chooseTest();
	updateVerifierSettings();
	renderFlagPicker();
	updatePlanPreview();
	loadVerifiedFlags().catch(console.error);
}

function chooseTest() {
	const test = (selectedVerifier()?.tests || []).find((t) => t.name === document.querySelector("#builtinTest").value);
	if (!test) return;
	document.querySelector("#entrypoint").value = test.entrypoint || "";
	document.querySelector("#configs").value = test.config || "";
	document.querySelector("#language").value = test.language || "tla";
	updateEstimate();
}

function updateVerifierSettings() {
	const name = selectedVerifier()?.name;
	const id = selectedVerifier()?.id;
	if (lastVerifierId !== null && lastVerifierId !== id) {
		document.querySelector("#customArgs").value = "";
		delete flagOptions[name];
	}
	lastVerifierId = id;
	const apalache = name === "apalache";
	const quint = name === "quint";
	const tlaps = name === "tlaps";
	document.querySelector("#apalacheSettings").hidden = !apalache;
	document.querySelector("#quintSettings").hidden = !quint;
	document.querySelector("#tlapsSettings").hidden = !tlaps;
	document.querySelector("#tlcSettings").hidden = name !== "tlc";
	if (quint) {
		document.querySelector("#language").value = "quint";
		if (document.querySelector("#entrypoint").value.endsWith(".tla")) document.querySelector("#entrypoint").value = "Counter.qnt";
		document.querySelector("#configs").value = "";
	}
	if (tlaps) {
		document.querySelector("#language").value = "tla";
		document.querySelector("#configs").value = "";
	}
	if (apalache) {
		const minimum = document.querySelector("#memoryMin");
		const maximum = document.querySelector("#memoryMax");
		if (Number(minimum.value) < 4096) minimum.value = 4096;
		if (Number(maximum.value) < 4096) maximum.value = 8192;
		document.querySelector("#language").value = "tla";
	}
	updateEstimate();
	renderFlagPicker();
	updatePlanPreview();
}

function showSource() {
	const mode = document.querySelector("#sourceType").value;
	for (const name of ["builtin", "inline", "github"]) document.querySelector("#" + name + "Source").hidden = name !== mode;
	if (mode === "builtin") chooseTest();
}

function addFiles(items) {
	for (const file of items) files.set(file.webkitRelativePath || file.name, file);
	document.querySelector("#fileNames").textContent = [...files.keys()].join(", ");
}

function githubSource() {
	const repository = document.querySelector("#repo").value.trim();
	const commit = document.querySelector("#commit").value.trim();
	const paths = document
		.querySelector("#githubPaths")
		.value.split("\n")
		.map((x) => x.trim())
		.filter(Boolean);
	return { type: "github", repository, commit, ...(paths.length ? { paths } : {}) };
}

function setGitHubFiles(repo, commit, model, config, files) {
	document.querySelector("#repo").value = repo;
	document.querySelector("#commit").value = commit;
	document.querySelector("#entrypoint").value = model;
	document.querySelector("#configs").value = config;
	document.querySelector("#githubPaths").value = files.join("\n");
	document.querySelector("#configReviewResult").hidden = true;
	document.querySelector("#configReviewStatus").textContent = "";
	updateEstimate();
	updatePlanPreview();
}

document.querySelector("#applyGitHubLink").onclick = () => {
	const status = document.querySelector("#githubStatus");
	try {
		const url = new URL(document.querySelector("#githubLink").value.trim());
		const parts = url.pathname.slice(1).split("/");
		const [owner, repo, type, sha] = parts;
		if (url.origin !== "https://github.com" || url.username || url.password || !owner || !repo || !["tree", "blob"].includes(type) || !/^[a-f0-9]{40}$/i.test(sha)) throw new Error("Use a public GitHub file or folder link with a full commit SHA.");
		let path = decodeURIComponent(parts.slice(4).join("/")).replace(/\/$/, "");
		if (type === "tree") {
			const file = document.querySelector("#githubFilename").value.trim();
			if (!file) throw new Error("Enter the model filename for this folder.");
			path = path ? path + "/" + file : file;
		}
		if (!/\.(tla|qnt)$/.test(path)) throw new Error("Select a .tla or .qnt model.");
		const needsConfig = path.endsWith(".tla") && selectedVerifier()?.name !== "tlaps";
		const config = needsConfig ? path.slice(0, -4) + ".cfg" : "";
		setGitHubFiles("https://github.com/" + owner + "/" + repo, sha, path, config, []);
		document.querySelector("#modelOptions").open = needsConfig;
		status.textContent = config ? "Check the suggested config path below or clear it if unused." : "Model path filled in.";
	} catch (error) {
		status.textContent = error instanceof TypeError ? "Enter a valid GitHub link." : error.message;
	}
};

document.querySelector("#twoPhaseExample").onclick = async () => {
	const status = document.querySelector("#githubStatus");
	try {
		const job = await api("/static/two-phase.json");
		const selector = document.querySelector("#verifier");
		const option = Array.from(selector.options).find((x) => x.value === "tlc@1.7.4") || Array.from(selector.options).find((x) => x.value.startsWith("tlc@"));
		if (!option) throw new Error("Register TLC to run this example.");
		selector.value = option.value;
		updateTests();
		const { source, verification } = job;
		document.querySelector("#githubLink").value = source.repository + "/blob/" + source.commit + "/" + verification.entrypoint;
		document.querySelector("#githubFilename").value = "";
		document.querySelector("#batchName").value = verification.name;
		document.querySelector("#language").value = "tla";
		document.querySelector("#tlcMode").value = "modelcheck";
		for (const key of ["cases", "faultScenarios", "parameterFile", "parameterSets", "customArgs", "tlcSeed"]) {
			document.querySelector("#" + key).value = "";
		}
		document.querySelector("#sweepRows").replaceChildren();
		document.querySelector("#tlcCoverage").value = 0;
		document.querySelector("#tlcDepth").value = 20;
		document.querySelector("#tlcSimulationRuns").value = 100;
		document.querySelector("#cpuMin").value = document.querySelector("#cpuMax").value = 1;
		document.querySelector("#memoryMin").value = document.querySelector("#memoryMax").value = 1024;
		document.querySelector("#timeout").value = 120;
		setGitHubFiles(source.repository, source.commit, verification.entrypoint, verification.config, source.paths);
		document.querySelector("#configReviewBlock").open = true;
		status.textContent = "Three files selected. Preview the configuration to see the type invariant.";
	} catch (error) {
		status.textContent = error.message;
	}
};

function showRunEvidence(target, run) {
	if (run.source_links?.model) {
		const links = el("div");
		links.className = "linkPills";
		for (const name of ["folder", "model", "config"]) {
			const url = run.source_links[name];
			if (!url?.startsWith("https://github.com/")) continue;
			const link = el("a", "GitHub " + name);
			link.href = url;
			link.target = "_blank";
			link.rel = "noopener noreferrer";
			links.appendChild(link);
		}
		target.appendChild(links);
	}
	for (const event of run.retry_events || []) {
		const title = event.runner_changed === true ? "Memory retry on a different runner" : event.runner_changed === false ? "Memory retry on the same runner" : "Memory retry";
		const section = resultSection(target, title);
		section.classList.add("memoryRetry");
		const details = el("div");
		details.className = "retryPair";
		for (const side of ["from", "to"]) {
			const item = el("div");
			const number = event[side + "_attempt"];
			const capacity = event[side + "_capacity_MB"];
			const status = side === "from" ? "RESOURCE_EXHAUSTED" : event.outcome;
			item.append(el("strong", "Attempt " + number + " on " + (event[side + "_runner"] || "unknown runner")), statusLabel(status));
			item.append(el("p", event[side + "_limit_MB"] + " MB limit" + (capacity ? " of " + capacity + " MB capacity" : "")));
			details.appendChild(item);
		}
		section.append(details);
		if (event.docker_oom_killed) section.appendChild(el("small", "Docker recorded an out-of-memory kill on attempt " + event.from_attempt + "."));
		const copy = el("button", "Copy retry event");
		copy.type = "button";
		copy.onclick = () => navigator.clipboard.writeText(JSON.stringify(event, null, 2));
		section.appendChild(copy);
	}
}

async function createJob(event) {
	event.preventDefault();
	const status = document.querySelector("#submitStatus");
	status.textContent = "Submitting...";
	try {
		const verifier = selectedVerifier();
		if (!verifier) throw new Error("Choose a verifier");
		const mode = document.querySelector("#sourceType").value;
		let source;
		if (mode === "builtin") source = { type: "builtin", name: document.querySelector("#builtinTest").value };
		if (mode === "github") source = githubSource();
		if (mode === "inline") {
			const content = {};
			for (const [name, file] of files) content[name] = await file.text();
			source = { type: "inline", files: content };
		}
		const configLines = document
			.querySelector("#configs")
			.value.split(/[\n,]/)
			.map((x) => x.trim())
			.filter(Boolean);
		const verification = {
			name: document.querySelector("#batchName").value.trim(),
			language: document.querySelector("#language").value,
			entrypoint: document.querySelector("#entrypoint").value.trim(),
			configs: configLines.length ? configLines : [null],
		};
		const caseLines = document
			.querySelector("#cases")
			.value.split("\n")
			.map((x) => x.trim())
			.filter(Boolean);
		if (caseLines.length) {
			verification.cases = caseLines.map((line) => {
				const [entrypoint, configText = ""] = line.split("|").map((x) => x.trim());
				if (!entrypoint) throw new Error("A case needs an entrypoint");
				const configs = configText
					.split(",")
					.map((x) => x.trim())
					.filter(Boolean);
				return { entrypoint, configs: configs.length ? configs : [null] };
			});
		}
		if (verifier.name === "apalache") {
			const apalache = {
				mode: document.querySelector("#apalacheMode").value,
				length: Number(document.querySelector("#apalacheLength").value),
				max_run: Number(document.querySelector("#apalacheMaxRun").value),
				run_safety: document.querySelector("#apalacheSafety").checked,
				run_temporal: document.querySelector("#apalacheTemporalCheck").checked,
			};
			const invariant = document.querySelector("#apalacheInvariant").value.trim();
			const property = document.querySelector("#apalacheProperty").value.trim();
			const temporal = document.querySelector("#apalacheTemporal").value.trim();
			if (temporal) apalache.temporal = temporal;
			if (!apalache.run_safety && !apalache.run_temporal) throw new Error("Select at least one safety or temporal check");
			if (apalache.run_temporal && !temporal) throw new Error("Enter a temporal property operator");
			if (invariant) apalache.invariant = invariant;
			if (property) apalache.property = property;
			if (apalache.mode === "inductive" && !invariant) throw new Error("Inductive mode needs an invariant operator");
			if (verification.language !== "tla") throw new Error("Apalache needs TLA+ input");
			verification.apalache = apalache;
		}
		if (verifier.name === "tlc") {
			const mode = document.querySelector("#tlcMode").value;
			const seed = document.querySelector("#tlcSeed").value.trim();
			verification.tlc = {
				mode,
				coverage_interval: Number(document.querySelector("#tlcCoverage").value),
				simulation_depth: Number(document.querySelector("#tlcDepth").value),
				simulation_runs: Number(document.querySelector("#tlcSimulationRuns").value),
			};
			if (seed) verification.tlc.seed = Number(seed);
		}
		if (verifier.name === "quint") verification.quint = { mode: document.querySelector("#quintMode").value, backend: "tlc" };
		const rawFaults = document.querySelector("#faultScenarios").value.trim();
		if (rawFaults) {
			try {
				verification.fault_scenarios = JSON.parse(rawFaults);
			} catch {
				throw new Error("Fault scenarios must be a JSON array");
			}
			if (!Array.isArray(verification.fault_scenarios) || !verification.fault_scenarios.length) throw new Error("Fault scenarios need at least one named scenario");
			if (!["tlc", "apalache"].includes(verifier.name)) throw new Error("Fault scenarios require TLC or Apalache");
		}
		const customArgs = document.querySelector("#customArgs").value.trim();
		if (customArgs) {
			try {
				verification.custom_args = JSON.parse(customArgs);
			} catch {
				throw new Error("Extra arguments must be a JSON array");
			}
			if (!Array.isArray(verification.custom_args)) throw new Error("Extra arguments must be a JSON array");
		}
		const parameterFile = document.querySelector("#parameterFile").value.trim();
		if (parameterFile) verification.parameter_file = parameterFile;
		const parameters = readParameterInputs();
		if (Object.keys(parameters.sweeps).length) verification.sweeps = parameters.sweeps;
		if (parameters.parameter_sets.length) verification.parameter_sets = parameters.parameter_sets;
		const choice = { name: verifier.name, version: verifier.version };
		if (document.querySelector("#verifier").value.endsWith("@default")) {
			choice.version = "default";
			choice.expected_version = verifier.version;
		}
		const body = {
			source,
			verifier: choice,
			verification,
			resources: {
				cpu_min: Number(document.querySelector("#cpuMin").value),
				cpu_max: Number(document.querySelector("#cpuMax").value),
				memory_min_mb: Number(document.querySelector("#memoryMin").value),
				memory_max_mb: Number(document.querySelector("#memoryMax").value),
				timeout_seconds: Number(document.querySelector("#timeout").value),
			},
		};
		const job = await api("/api/v1/jobs", { method: "POST", body: JSON.stringify(body) });
		status.textContent = `Batch created: ${job.runs.length} runs`;
		activeRun = null;
		showView("runs", false);
		await selectJob(job.id, true);
		await refresh();
	} catch (error) {
		status.textContent = "Error: " + error.message;
	}
}

async function loadVerifiers() {
	verifierData = await api("/api/v1/verifiers");
	flagOptions = {};
	const dropdown = document.querySelector("#verifier");
	const table = document.querySelector("#verifiers");
	const previous = dropdown.value;
	dropdown.replaceChildren();
	table.replaceChildren();
	for (const name of new Set(verifierData.map((item) => item.name))) {
		const group = el("optgroup");
		group.label = name;
		const versions = verifierData.filter((item) => item.name === name);
		const active = versions.find((item) => item.is_default);
		if (active) option(group, name + "@default", `${name} - default (${active.version})`);
		for (const item of versions) option(group, name + "@" + item.version, `${name} ${item.version} - fixed`);
		dropdown.appendChild(group);
	}
	if (Array.from(dropdown.options).some((item) => item.value === previous)) dropdown.value = previous;
	for (const verifier of verifierData) {
		const row = el("tr");
		appendCell(row, verifier.name);
		appendCell(row, verifier.version);
		appendCell(row, verifier.is_default ? "Yes" : "");
		appendCell(row, (verifier.tests || []).length);
		table.appendChild(row);
	}
	const sources = document.querySelector("#sourceVerifier");
	if (sources) {
		const existing = sources.value;
		sources.replaceChildren();
		for (const verifier of verifierData) option(sources, verifier.id, `${verifier.name} ${verifier.version}`);
		if (verifierData.some((v) => v.id === existing)) sources.value = existing;
	}
	const versions = document.querySelector("#upgradeVerifier");
	if (versions) {
		const old = versions.value;
		versions.replaceChildren();
		for (const verifier of verifierData) option(versions, verifier.id, `${verifier.name} ${verifier.version}`);
		if (verifierData.some((item) => item.id === old)) versions.value = old;
	}
	if (role === "admin") loadPolicyStatus(true).catch(showUpdateError);
	try {
		const catalogs = await api("/api/v1/verifier-options");
		for (const [name, item] of Object.entries(catalogs)) {
			flagOptions[name] = { url: item.url, flags: [], documented_flags: item.flags || [] };
		}
	} catch (error) {
		console.warn("Bundled documentation unavailable:", error.message);
	}
	updateTests();
}

async function loadRunners() {
	const data = await api("/api/v1/runners");
	const table = document.querySelector("#runners");
	table.replaceChildren();
	for (const runner of data) {
		const row = el("tr");
		appendCell(row, runner.id);
		appendCell(row, runner.state);
		appendCell(row, `${(runner.host_os || "linux").toUpperCase()} - ${runner.platform}`);
		appendCell(row, (runner.verifier_images || []).length + " installed");
		progressCell(row, runner.resources.cpu_used, runner.resources.cpu_total, "CPU");
		progressCell(row, runner.resources.memory_used_mb, runner.resources.memory_total_mb, "MB");
		const cell = el("td");
		if (role === "admin" || role === "operator") {
			const button = el("button", "Details");
			button.onclick = async () => {
				const details = await api("/api/v1/admin/runners/" + encodeURIComponent(runner.id));
				const panel = document.querySelector("#runnerDetails");
				panel.hidden = false;
				panel.textContent = JSON.stringify(details, null, 2);
			};
			cell.appendChild(button);
		} else cell.textContent = "-";
		row.appendChild(cell);
		table.appendChild(row);
	}
	return data;
}

function statusLabel(status) {
	const span = el("span", status === "no_violation_observed" ? "No violation observed" : status);
	span.className = "statusPill " + status.toLowerCase().replace(/[^a-z_]/g, "");
	return span;
}

function resultCounts(summary) {
	if (!summary) return "-";
	const parts = [];
	for (const [label, count] of [
		["Pass", summary.succeeded],
		["Violations", summary.violated],
		["Errors", summary.failed],
		["Cancelled", summary.cancelled],
	]) {
		if (count) parts.push(`${count} ${label}`);
	}
	return parts.join(" - ") || "No results yet";
}

function progressView(summary) {
	const wrap = el("div");
	wrap.className = "batchProgress";
	const bar = el("progress");
	bar.max = summary?.total || 1;
	bar.value = summary?.completed || 0;
	wrap.append(bar, el("small", `${summary?.completed || 0} / ${summary?.total || 0} complete`));
	return wrap;
}

async function loadJobs() {
	const data = await api("/api/v1/jobs");
	const table = document.querySelector("#jobs");
	table.replaceChildren();
	for (const job of data) {
		const row = el("tr");
		if (activeJob === job.id) row.className = "selectedRow";
		const name = el("td");
		name.append(el("strong", job.name || job.id.slice(0, 8)), el("small", job.id));
		row.appendChild(name);
		appendCell(row, `${job.verifier.name} ${job.verifier.version}`);
		const status = el("td");
		status.appendChild(statusLabel(job.status));
		if (job.queue_reason) status.appendChild(el("small", job.queue_reason));
		row.appendChild(status);
		const progress = el("td");
		progress.appendChild(progressView(job.summary));
		row.appendChild(progress);
		appendCell(row, resultCounts(job.summary));
		appendCell(row, job.created_at ? new Date(job.created_at).toLocaleString() : "-");
		const action = el("td");
		const button = el("button", "Open batch");
		button.onclick = () => selectJob(job.id, true);
		action.appendChild(button);
		row.appendChild(action);
		table.appendChild(row);
	}
	if (!newestLoaded) {
		newestLoaded = true;
		const requested = new URLSearchParams(location.hash.slice(1)).get("batch");
		const selected = data.find((job) => job.id === requested) || data[0];
		if (selected) {
			activeJob = selected.id;
			document.querySelector("#selectedJob").textContent = selected.name;
		}
	}
	return data;
}

async function selectJob(jobId, scroll = false) {
	activeJob = jobId;
	showView("runs", false);
	activeRun = null;
	lastDetailKey = null;
	document.querySelector("#details").textContent = "Choose a run to see its results.";
	history.replaceState(null, "", "#batch=" + encodeURIComponent(jobId));
	await loadRuns();
	await loadJobs();
	if (scroll) document.querySelector("#batchPanel").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function loadRuns() {
	if (!activeJob) return;
	const job = await api("/api/v1/jobs/" + encodeURIComponent(activeJob));
	document.querySelector("#selectedJob").textContent = job.name;
	document.querySelector("#batchIdLine").textContent = "Batch ID: " + job.id;
	activePlan = job.check_plan;
	document.querySelector("#cancelJob").hidden = !job.summary || job.summary.completed === job.summary.total;
	const overview = document.querySelector("#batchOverview");
	overview.replaceChildren();
	overview.append(el("strong", job.source?.description || ""), el("span", `${job.verifier.name} ${job.verifier.version}`), statusLabel(job.status), el("span", resultCounts(job.summary)));
	if (job.queue_reason) overview.appendChild(el("span", "Waiting: " + job.queue_reason));
	overview.appendChild(progressView(job.summary));
	const table = document.querySelector("#runs");
	table.replaceChildren();
	for (const run of job.runs || []) {
		const row = el("tr");
		if (activeRun === run.id) row.className = "selectedRow";
		appendCell(row, run.case_name || run.entrypoint || "-");
		appendCell(row, run.config || "Default");
		appendCell(row, Object.keys(run.parameters || {}).length ? JSON.stringify(run.parameters) : "-");
		const status = el("td");
		status.appendChild(statusLabel(run.status));
		row.appendChild(status);
		appendCell(row, run.runner_id || "-");
		const plan = job.check_plan;
		let method = plan?.method || job.verifier.name;
		if (plan?.max_steps != null) {
			const label = method === "inductive" ? "temporal check up to" : "up to";
			method += ` - ${label} ${plan.max_steps} steps`;
		}
		appendCell(row, method);
		let progress = "-";
		if (run.progress) {
			const elapsed = run.progress.elapsed_seconds === undefined ? "" : ` (${run.progress.elapsed_seconds}s)`;
			progress = `${run.progress.stage}${elapsed}: ${run.progress.detail || ""}`;
			const counters = [];
			if (run.progress.states_generated !== undefined) counters.push(`${run.progress.states_generated.toLocaleString()} generated`);
			if (run.progress.states_checked !== undefined) counters.push(`${run.progress.states_checked.toLocaleString()} sampled states checked`);
			if (run.progress.states_left !== undefined) counters.push(`${run.progress.states_left.toLocaleString()} in queue`);
			if (run.progress.depth !== undefined) counters.push(`depth ${run.progress.depth}`);
			if (run.progress.steps_checked !== undefined) counters.push(`step ${run.progress.steps_checked}/${run.progress.max_steps}`);
			if (counters.length) progress = counters.join(" - ") + " | " + progress;
		}
		if (run.elapsed_seconds !== undefined) progress += ` - ${Math.round(run.elapsed_seconds)}s total`;
		else if (run.queued_seconds !== undefined) progress += ` - ${Math.round(run.queued_seconds)}s waiting`;
		appendCell(row, progress);
		const cell = el("td");
		const button = el("button", "Details");
		button.onclick = () => selectRun(run.id);
		cell.appendChild(button);
		row.appendChild(cell);
		table.appendChild(row);
	}
	if (activeRun) await loadRunDetail();
	return job;
}

async function selectRun(runId) {
	activeRun = runId;
	lastDetailKey = null;
	await loadRuns();
	document.querySelector("#runPanel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function resultStat(label, value) {
	const wrap = el("div");
	wrap.className = "resultStat";
	wrap.append(el("small", label), el("strong", String(value ?? "-")));
	return wrap;
}

function resultSection(parent, title) {
	const section = el("section");
	section.className = "resultSection";
	section.appendChild(el("h3", title));
	parent.appendChild(section);
	return section;
}

function traceViewer(parent, trace, title) {
	if (!Array.isArray(trace) || !trace.length) return;
	const section = resultSection(parent, `${title} - ${trace.length} recorded states`);
	const track = el("div");
	track.className = "traceTrack";
	for (const [index, state] of trace.entries()) {
		const detail = el("details");
		detail.className = "traceState";
		if (index === 0) detail.open = true;
		const summary = el("summary", `State ${state.state ?? index + 1}`);
		const code = el("pre", state.text || JSON.stringify(state, null, 2));
		detail.append(summary, code);
		track.appendChild(detail);
	}
	section.appendChild(track);
}

function progressHistory(parent, history) {
	if (!Array.isArray(history) || history.length < 2) return;
	const entries = history.filter((x) => Number.isFinite(x.states_left));
	if (entries.length < 2) return;
	const section = resultSection(parent, "State queue over time");
	section.appendChild(el("p", "These are observed states remaining in TLC's exploration queue, not a completion percentage."));
	const chart = el("div");
	chart.className = "miniChart";
	const max = Math.max(1, ...entries.map((x) => x.states_left));
	for (const item of entries) {
		const bar = el("div");
		bar.className = "miniBar";
		bar.style.height = Math.max(4, (100 * item.states_left) / max) + "%";
		bar.title = `${item.states_left} states left - ${item.at_seconds ?? "?"} seconds`;
		chart.appendChild(bar);
	}
	section.append(chart, el("small", `${entries[0].states_left.toLocaleString()} -> ${entries.at(-1).states_left.toLocaleString()} states left`));
}

async function loadRunDetail() {
	if (!activeJob || !activeRun) return;
	const run = await api(`/api/v1/jobs/${encodeURIComponent(activeJob)}/runs/${encodeURIComponent(activeRun)}`);
	const detailKey = JSON.stringify([run.id, run.status, run.progress, run.result, run.attempt]);
	if (detailKey === lastDetailKey) return;
	lastDetailKey = detailKey;
	const target = document.querySelector("#details");
	target.replaceChildren();
	const result = run.result || {};
	const hero = el("div");
	hero.className = "resultHero";
	const heading = el("div");
	heading.append(el("h3", run.entrypoint || "Run details"), el("p", `${run.verifier.name} ${run.verifier.version} - Configuration: ${run.config || "default"} - Run ID: ${run.id}`));
	const copy = el("button", "Copy run ID");
	copy.type = "button";
	copy.onclick = () => navigator.clipboard.writeText(run.id);
	hero.append(heading, statusLabel(run.status), copy);
	target.appendChild(hero);
	showRunEvidence(target, run);
	const evidence = el("p");
	evidence.className = "evidenceNote";
	const method = result.method || activePlan?.method || "";
	if (method === "inductive") {
		evidence.textContent = "Inductive check: base case and preservation are checked separately. Inspect every phase before treating the invariant as proved.";
	} else if (method === "simulation" || method === "simulate") {
		evidence.textContent = "Simulation checks sampled behaviors. Other behaviors can still violate the property.";
	} else if (method === "bounded") {
		evidence.textContent = "This check covers executions up to the selected bound. Longer executions may still violate the property.";
	} else if (method === "explicit_state") {
		evidence.textContent = "TLC explores reachable states. Check the final result for completion.";
	} else {
		evidence.textContent = `Verifier result: ${run.status.toLowerCase().replaceAll("_", " ")}.`;
	}
	target.appendChild(evidence);
	const metrics = result.metrics || {};
	const stats = el("div");
	stats.className = "resultStats";
	stats.append(
		resultStat("Elapsed", run.elapsed_seconds === undefined ? "-" : run.elapsed_seconds + " s"),
		resultStat("Attempts", run.attempt),
		method === "inductive" ? resultStat("Temporal bound", activePlan?.max_steps ?? "-") : resultStat("Bound / depth", metrics.bound ?? result.bound ?? metrics.depth ?? activePlan?.max_steps ?? "-"),
		resultStat("States generated", metrics.states_generated === undefined ? "-" : metrics.states_generated.toLocaleString()),
		resultStat("States checked", metrics.states_checked === undefined ? "-" : metrics.states_checked.toLocaleString()),
		resultStat("States left", metrics.states_left === undefined ? "-" : metrics.states_left.toLocaleString()),
		resultStat("Distinct states", metrics.distinct_states?.toLocaleString() ?? "-"),
		resultStat("Trace states", result.trace?.length ?? metrics.trace_steps ?? "-"),
		resultStat("Transitions", result.trace?.length ? result.trace.length - 1 : "-"),
	);
	target.appendChild(stats);
	const usage = result.resource_usage || run.progress?.resource_usage;
	const performance = run.performance || {};
	if (usage || run.attempts?.length) {
		const section = resultSection(target, "Resource usage and attempts");
		const grid = el("div");
		grid.className = "resultStats";
		const values = [
			["Memory limit", formatMetric(usage?.memory_limit_MB, "MB")],
			["Sampled peak RAM", formatMetric(usage?.sampled_peak_memory_MB, "MB")],
			["Latest memory", formatMetric(usage?.latest?.memory_MB, "MB")],
			["Observed CPU time", formatMetric(usage?.observed_cpu_seconds, "CPU s")],
			["Latest CPU", formatMetric(usage?.latest?.cpu_cores, "cores")],
			["Samples", usage?.sample_count ?? 0],
			["Initial queue time", formatMetric(performance.queue_seconds, "s")],
			["Turnaround", formatMetric(performance.turnaround_seconds, "s")],
		];
		for (const [label, value] of values) grid.append(resultStat(label, value));
		section.append(grid);
		const table = el("table");
		const heading = el("tr");
		for (const label of ["Attempt", "Runner", "Limit (MB)", "Peak (MB)", "CPU s", "Time (s)", "Status"]) heading.append(el("th", label));
		table.append(heading);
		for (const attempt of run.attempts || []) {
			const row = el("tr");
			for (const value of [attempt.attempt, attempt.runner_id, attempt.memory_mb, formatMetric(attempt.resource_usage?.sampled_peak_memory_MB), formatMetric(attempt.resource_usage?.observed_cpu_seconds), attempt.duration_seconds, attempt.status]) appendCell(row, value ?? "-");
			table.append(row);
		}
		section.append(table);
		for (const attempt of run.attempts || []) {
			const samples = attempt.resource_usage?.samples || [];
			if (!samples.length) continue;
			const details = el("details");
			details.append(el("summary", `Resource samples for attempt ${attempt.attempt}`));
			const sampleTable = el("table");
			const sampleHeading = el("tr");
			for (const label of ["Elapsed (s)", "Memory (MB)", "CPU cores"]) sampleHeading.append(el("th", label));
			sampleTable.append(sampleHeading);
			for (const sample of samples) {
				const row = el("tr");
				for (const value of [sample.elapsed_seconds, sample.memory_MB, sample.cpu_cores]) appendCell(row, value ?? "-");
				sampleTable.append(row);
			}
			details.append(sampleTable);
			section.append(details);
		}
	}
	if (result.summary) {
		const line = el("p", result.summary);
		line.className = "resultSummary";
		target.appendChild(line);
	}
	if (result.coverage) {
		const section = resultSection(target, "TLC action coverage");
		section.appendChild(el("p", result.coverage.note || "Coverage counts evaluated actions, not a percentage of source code."));
		const table = el("table");
		const heading = el("tr");
		heading.append(el("th", "Action / operator"), el("th", "Evaluations"));
		table.appendChild(heading);
		for (const item of result.coverage.actions || []) {
			const row = el("tr");
			appendCell(row, item.action);
			appendCell(row, item.count);
			table.appendChild(row);
		}
		section.appendChild(table);
		if (result.coverage.raw_excerpt) {
			const rawCoverage = el("details");
			rawCoverage.append(el("summary", "Raw TLC coverage output"), el("pre", result.coverage.raw_excerpt));
			section.appendChild(rawCoverage);
		}
	}
	if (result.failure) {
		const section = resultSection(target, "Problem detected");
		const issue = el("div", result.failure.message || result.failure.kind || "Check failed");
		issue.className = "resultIssue";
		section.appendChild(issue);
		if (result.failure.property) section.appendChild(el("p", `Property: ${result.failure.property}`));
		if (result.failure.location) section.appendChild(el("p", `Location: ${result.failure.location.module}:${result.failure.location.line}`));
	}
	const checks = result.checks || result.properties || [];
	if (checks.length) {
		const section = resultSection(target, "Checks performed");
		const grid = el("div");
		grid.className = "checkGrid";
		for (const item of checks) {
			const check = el("div");
			check.className = "checkItem";
			check.append(el("strong", item.name || item.property || item.kind || "Property"), statusLabel(item.status || "unknown"));
			check.appendChild(el("small", [item.kind, item.property, item.bound === undefined ? "" : `up to ${item.bound} step(s)`].filter(Boolean).join(" - ")));
			grid.appendChild(check);
		}
		section.appendChild(grid);
	} else if (activePlan?.checks?.length) {
		const section = resultSection(target, "Configured checks");
		section.appendChild(el("p", activePlan.checks.join(" then ")));
	}
	traceViewer(target, result.trace, "Counterexample trace");
	traceViewer(target, result.example_trace, "Example trace (not a violation)");
	if (result.failure?.kind?.includes("violation") && !result.trace?.length) {
		target.appendChild(el("p", "A violation was reported, but no structured counterexample trace was found. See raw verifier output."));
	}
	progressHistory(target, result.exploration_history || run.progress?.history);
	if (result.stages?.length || result.runner_stages?.length) {
		const section = resultSection(target, "Execution timeline");
		const list = el("div");
		list.className = "stageList";
		for (const item of [...(result.runner_stages || []), ...(result.stages || [])]) {
			const row = el("div");
			row.append(el("span", item.name.replaceAll("_", " ")), el("strong", `${item.duration_seconds ?? 0}s`));
			list.appendChild(row);
		}
		section.appendChild(list);
	}
	if (run.progress && !result.status) {
		const section = resultSection(target, "Live progress");
		section.appendChild(el("pre", JSON.stringify(run.progress, null, 2)));
	}
	const raw = el("details");
	raw.className = "detailsBlock";
	raw.append(
		el("summary", "Raw diagnostics, attempts & metadata"),
		el("pre", JSON.stringify({ parameters: run.parameters, attempts: run.attempts, diagnostics: result.diagnostics, log_tail: result.log_tail, metrics, progress: run.progress, selected_properties: result.selected_properties }, null, 2)),
	);
	target.appendChild(raw);
}

let metricsData = null;

function formatMetric(value, unit = "") {
	return value == null ? "Not measured" : `${value}${unit ? " " + unit : ""}`;
}

async function loadPlatformMetrics() {
	const hours = document.querySelector("#metricHours").value;
	const data = await api("/api/v1/metrics?hours=" + hours);
	metricsData = data;
	const target = document.querySelector("#platformMetrics");
	const sections = [
		[
			"Current runner capacity",
			[
				["CPU reserved", `${data.capacity.cpu_used} / ${data.capacity.cpu_total} cores`],
				["RAM reserved", `${data.capacity.memory_used_mb} / ${data.capacity.memory_total_mb} MB`],
				["Sampled verifier memory", formatMetric(data.live.sampled_memory_MB, "MB")],
				["Sampled verifier CPU", formatMetric(data.live.sampled_cpu_cores, "cores")],
				["Active runs", data.live.active_runs],
				["Runs with memory samples", data.live.memory_sampled_runs],
			],
		],
		[
			"Performance in selected window",
			[
				["Accounts submitting jobs", data.summary.submitting_accounts],
				["Batches", data.summary.batches],
				["Runs", data.summary.runs],
				["Completed runs", data.summary.completed_runs],
				["Attempts", data.summary.attempts],
				["OOM attempts", data.summary.oom_attempts],
				["Retried runs", data.summary.retried_runs],
				["Recovered OOM runs", data.summary.recovered_oom_runs],
				["Total attempt runtime", formatMetric(data.summary.total_attempt_runtime_seconds, "s")],
				["Measured attempts", data.summary.measured_attempts],
				["Median queue time", formatMetric(data.summary.p50_queue_seconds, "s")],
				["95th percentile queue time", formatMetric(data.summary.p95_queue_seconds, "s")],
				["Median turnaround", formatMetric(data.summary.p50_turnaround_seconds, "s")],
				["95th percentile turnaround", formatMetric(data.summary.p95_turnaround_seconds, "s")],
				["Observed CPU time", formatMetric(data.summary.observed_cpu_seconds, "CPU s")],
				["Largest sampled peak", formatMetric(data.summary.largest_sampled_peak_memory_MB, "MB")],
			],
		],
	];
	target.replaceChildren();
	for (const [name, values] of sections) {
		const section = resultSection(target, name);
		const grid = el("div");
		grid.className = "resultStats";
		for (const [label, value] of values) grid.append(resultStat(label, value));
		section.append(grid);
	}
	document.querySelector("#metricsNote").textContent = `Scope: ${data.scope}. Snapshot: ${data.generated_at}. Live values use the latest available samples, not a synchronized measurement.`;
}

document.querySelector("#metricHours").onchange = () => loadPlatformMetrics().catch(console.error);
document.querySelector("#downloadMetrics").onclick = () => {
	if (!metricsData) return;
	const url = URL.createObjectURL(new Blob([JSON.stringify(metricsData, null, 2)], { type: "application/json" }));
	const link = el("a");
	link.href = url;
	link.download = "verification-metrics.json";
	link.click();
	URL.revokeObjectURL(url);
};

async function refresh() {
	if (busyRefresh) return;
	busyRefresh = true;
	try {
		const [runners, jobs] = await Promise.all([loadRunners(), loadJobs()]);
		const running = jobs.filter((j) => j.status === "RUNNING").length;
		const queued = jobs.filter((j) => j.status === "QUEUED").length;
		const data = [
			["Runners", runners.length],
			["Busy runners", runners.filter((r) => r.state === "busy").length],
			["Running batches", running],
			["Queued batches", queued],
		];
		const summary = document.querySelector("#summary");
		summary.replaceChildren();
		for (const [label, number] of data) {
			const card = el("div");
			card.className = "card";
			card.append(el("strong", String(number)), el("span", label));
			summary.appendChild(card);
		}
		await loadRuns();
		if (currentView === "metrics") await loadPlatformMetrics();
	} catch (error) {
		console.error(error);
	} finally {
		busyRefresh = false;
	}
}

function addSweepRow(name = "", type = "range") {
	const row = el("div");
	row.className = "paramRow";
	row.innerHTML = `
        <label>Parameter name<input class="parameterName" placeholder="MaxEpoch"></label>
        <label>Mode<select class="parameterMode"><option value="range">Range</option><option value="values">Value list</option></select></label>
        <label class="parameterRange">From<input class="parameterStart" type="number" value="1"></label>
        <label class="parameterRange">To<input class="parameterStop" type="number" value="10"></label>
        <label class="parameterRange">Step<input class="parameterStep" type="number" min="1" value="1"></label>
        <label class="parameterValues" hidden>Values (one per line)<textarea class="parameterList" rows="3" placeholder='1&#10;2&#10;{"c1", "c2"}'></textarea></label>
        <button class="removeSweep" type="button">Remove</button>`;
	row.querySelector(".parameterName").value = name;
	row.querySelector(".parameterMode").value = type;
	const mode = row.querySelector(".parameterMode");
	function updateMode() {
		const explicit = mode.value === "values";
		row.querySelectorAll(".parameterRange").forEach((item) => (item.hidden = explicit));
		row.querySelector(".parameterValues").hidden = !explicit;
		updateEstimate();
	}
	row.querySelector(".removeSweep").onclick = () => {
		row.remove();
		updateEstimate();
	};
	mode.onchange = updateMode;
	row.addEventListener("input", updateEstimate);
	document.querySelector("#sweepRows").appendChild(row);
	updateMode();
}

function readParameterInputs() {
	const sweeps = {};
	let sweepCount = 1;
	for (const row of document.querySelectorAll(".paramRow")) {
		const name = row.querySelector(".parameterName").value.trim();
		if (!name) continue;
		if (!/^[A-Za-z][A-Za-z0-9_]*$/.test(name)) throw new Error("Invalid parameter name: " + name);
		if (Object.hasOwn(sweeps, name)) throw new Error("Duplicate parameter: " + name);
		if (row.querySelector(".parameterMode").value === "values") {
			const values = row
				.querySelector(".parameterList")
				.value.split("\n")
				.map((x) => x.trim())
				.filter(Boolean);
			if (!values.length) throw new Error("Add values for " + name);
			sweeps[name] = { values: values.map((x) => (/^-?\d+$/.test(x) ? Number(x) : x)) };
			sweepCount *= values.length;
		} else {
			const start = Number(row.querySelector(".parameterStart").value);
			const stop = Number(row.querySelector(".parameterStop").value);
			const step = Number(row.querySelector(".parameterStep").value);
			if (![start, stop, step].every(Number.isInteger) || step < 1 || stop < start) {
				throw new Error("Invalid range for " + name);
			}
			sweeps[name] = { start, stop, step };
			sweepCount *= Math.floor((stop - start) / step) + 1;
		}
	}
	const rawSets = document.querySelector("#parameterSets").value.trim();
	let parameter_sets = [];
	if (rawSets) {
		try {
			parameter_sets = JSON.parse(rawSets);
		} catch {
			throw new Error("Exact combinations must be a valid JSON array");
		}
		if (!Array.isArray(parameter_sets) || !parameter_sets.length || parameter_sets.some((x) => !x || Array.isArray(x) || typeof x !== "object")) {
			throw new Error("Exact combinations must be an array of objects");
		}
		for (const group of parameter_sets) {
			for (const name of Object.keys(group)) {
				if (Object.hasOwn(sweeps, name)) throw new Error(name + " is used in both a sweep and exact combinations");
			}
		}
	}
	return { sweeps, parameter_sets, count: sweepCount * (parameter_sets.length || 1) };
}

function updateEstimate() {
	const element = document.querySelector("#runEstimate");
	try {
		const cases = document
			.querySelector("#cases")
			.value.split("\n")
			.map((x) => x.trim())
			.filter(Boolean);
		let configs = 0;
		if (cases.length) {
			for (const line of cases) {
				const count = (line.split("|")[1] || "").split(",").filter((x) => x.trim()).length;
				configs += Math.max(count, 1);
			}
		} else {
			configs = Math.max(
				document
					.querySelector("#configs")
					.value.split(/[\n,]/)
					.filter((x) => x.trim()).length,
				1,
			);
		}
		const parameters = readParameterInputs();
		let faultCount = 1;
		const faultText = document.querySelector("#faultScenarios").value.trim();
		if (faultText) {
			const scenarios = JSON.parse(faultText);
			if (!Array.isArray(scenarios) || !scenarios.length) throw new Error("Fault scenarios must be a non-empty array");
			faultCount = scenarios.length;
		}
		const total = configs * parameters.count * faultCount;
		element.textContent = `${total} ${total === 1 ? "run" : "runs"} in this batch${total > 100 ? " (maximum 100)" : ""}`;
		element.classList.toggle("error", total > 100);
	} catch (error) {
		element.textContent = error.message;
		element.classList.add("error");
	}
}

for (const id of ["configs", "cases", "parameterSets", "faultScenarios"]) {
	document.querySelector("#" + id).addEventListener("input", updateEstimate);
}
document.querySelector("#addSweep").onclick = () => addSweepRow();
addSweepRow();

document.querySelector("#sourceType").onchange = showSource;
document.querySelector("#verifier").onchange = updateTests;
document.querySelector("#builtinTest").onchange = chooseTest;
document.querySelector("#jobForm").onsubmit = createJob;
document.querySelector("#cancelJob").onclick = async () => {
	if (activeJob && confirm("Cancel all unfinished runs in this batch?")) {
		await api(`/api/v1/jobs/${encodeURIComponent(activeJob)}/cancel`, { method: "POST" });
		await refresh();
	}
};
const drop = document.querySelector("#dropZone");
drop.onclick = () => document.querySelector("#files").click();
document.querySelector("#files").onchange = (event) => addFiles(event.target.files);
drop.ondragover = (event) => {
	event.preventDefault();
	drop.classList.add("dragging");
};
drop.ondragleave = () => drop.classList.remove("dragging");
drop.ondrop = (event) => {
	event.preventDefault();
	drop.classList.remove("dragging");
	addFiles(event.dataTransfer.files);
};
loadVerifiers()
	.then(() => {
		updateEstimate();
		return refresh();
	})
	.catch(console.error);
setInterval(refresh, 2000);

function updatePlanPreview() {
	const node = document.querySelector("#selectedPlan");
	if (!node) return;
	const verifier = selectedVerifier()?.name;
	if (verifier === "apalache") {
		const checks = [];
		const mode = document.querySelector("#apalacheMode").value;
		if (document.querySelector("#apalacheSafety").checked) checks.push(mode === "inductive" ? "Inductive invariant" : mode === "simulate" ? "Safety simulation" : "Bounded safety");
		if (document.querySelector("#apalacheTemporalCheck").checked) checks.push("Bounded temporal property");
		const bound = document.querySelector("#apalacheLength").value;
		node.textContent = (checks.join(" then ") || "Select a check") + (mode === "inductive" ? " - induction: base 0 steps + preservation 1 step" + (checks.length > 1 ? ` - temporal bound up to ${bound}` : "") : ` - up to ${bound} steps`);
	} else if (verifier === "tlc") {
		const mode = document.querySelector("#tlcMode").value;
		node.textContent = mode === "simulate" ? `TLC - ${document.querySelector("#tlcSimulationRuns").value} sampled behaviors - up to ${document.querySelector("#tlcDepth").value} steps each` : "TLC - Exhaustive state exploration when the state space is finite";
		if (Number(document.querySelector("#tlcCoverage").value)) node.textContent += ` - action coverage every ${document.querySelector("#tlcCoverage").value} minute(s)`;
		node.textContent += " - invariants & properties from .cfg";
	} else if (verifier === "quint") node.textContent = "Quint - " + document.querySelector("#quintMode").value;
	else if (verifier === "tlaps") node.textContent = "TLAPS - Proof checking";
	else if (verifier === "memory-experiment") node.textContent = "Memory allocation experiment";
	else node.textContent = verifier ? verifier + " - Registered verifier" : "Select a verifier";
}

async function loadVerifiedFlags(force = false) {
	const verifier = selectedVerifier();
	if (!verifier) return;
	const requestId = ++optionsRequest;
	const status = document.querySelector("#flagStatus");
	status.textContent = "Checking flags installed for " + verifier.name + " " + verifier.version + "...";
	try {
		const url = force ? `/api/v1/admin/verifiers/${encodeURIComponent(verifier.id)}/refresh-flags` : `/api/v1/verifier-options?name=${encodeURIComponent(verifier.name)}&version=${encodeURIComponent(verifier.version)}`;
		const result = await api(url, force ? { method: "POST" } : {});
		if (requestId !== optionsRequest) return;
		flagOptions[verifier.name] = result;
		const label = result.source === "installed_cli" ? "Verified against installed CLI" : result.source === "verified_cache" ? "Cached CLI verification" : result.source === "offline_cache" ? "Using last known CLI flags (runner offline)" : "Showing documented options; runner verification unavailable";
		const docsNote = result.docs_source === "official_docs_cache" ? " - descriptions from documentation (cached)" : " - bundled descriptions";
		status.textContent = label + docsNote + (result.checked_at ? " - " + new Date(result.checked_at).toLocaleString() : "") + (result.warning ? " - " + result.warning : "") + (result.docs_warning ? " - " + result.docs_warning : "");
		renderFlagPicker();
	} catch (error) {
		if (requestId === optionsRequest) status.textContent = "Flag inspection unavailable: " + error.message;
	}
}

function renderFlagPicker() {
	const verifier = selectedVerifier()?.name;
	const data = flagOptions[verifier] || { flags: [], documented_flags: [] };
	const docs = document.querySelector("#flagDocs");
	docs.href = data.url || "#";
	const list = document.querySelector("#flagSuggestions");
	list.replaceChildren();
	const mode = verifier === "quint" ? document.querySelector("#quintMode").value : verifier === "apalache" ? document.querySelector("#apalacheMode").value : verifier === "tlc" ? "modelcheck" : "proof";
	const verified = new Set((data.flags || []).filter((item) => !item.modes || item.modes.includes(mode)).map((item) => item.name));
	const listed = (data.documented_flags || data.flags || []).filter((item) => !item.modes || item.modes.includes(mode));
	if (!listed.length) list.appendChild(el("p", "No optional flags are configured for this verifier. Use its tool-specific settings."));
	for (const flag of listed) {
		const line = el("div");
		line.className = "flagOption";
		const info = el("div");
		info.append(el("strong", flag.name), el("p", flag.description));
		const example = el("code", flag.example);
		info.appendChild(example);
		line.appendChild(info);
		const button = el("button", verified.has(flag.name) ? "Add" : "Not verified");
		button.type = "button";
		button.disabled = !verified.has(flag.name);
		button.title = verified.has(flag.name) ? "Use this checked flag" : "Runner CLI did not confirm this option; reference only";
		button.onclick = () => {
			const field = document.querySelector("#customArgs");
			let args = [];
			try {
				args = JSON.parse(field.value.trim() || "[]");
			} catch {
				alert("Fix the existing JSON arguments first");
				return;
			}
			if (!Array.isArray(args)) {
				alert("Arguments must be a JSON array");
				return;
			}
			const prefix = flag.name + "=";
			args = args.filter((arg) => !(typeof arg === "string" && (arg === flag.name || arg.startsWith(prefix))));
			args.push(flag.example);
			field.value = JSON.stringify(args, null, 2);
			field.focus();
		};
		line.appendChild(button);
		list.appendChild(line);
	}
}

for (const id of ["apalacheSafety", "apalacheTemporalCheck", "apalacheMode", "apalacheLength", "apalacheMaxRun", "quintMode", "tlcMode", "tlcCoverage", "tlcDepth", "tlcSimulationRuns", "tlcSeed"]) {
	document.querySelector("#" + id).addEventListener("change", () => {
		const induction = document.querySelector("#apalacheMode").value === "inductive";
		const safety = document.querySelector("#apalacheSafety");
		if (induction) safety.checked = true;
		safety.disabled = induction;
		updatePlanPreview();
		renderFlagPicker();
	});
}

if (role === "admin") {
	const sourceForm = document.querySelector("#sourceForm");
	sourceForm.onsubmit = async (event) => {
		event.preventDefault();
		const status = document.querySelector("#sourceStatus");
		const verifierId = document.querySelector("#sourceVerifier").value;
		const url = document.querySelector("#sourceUrl").value.trim();
		status.textContent = "Saving documentation source...";
		try {
			await api(`/api/v1/admin/verifiers/${encodeURIComponent(verifierId)}/flag-source`, { method: "PUT", body: JSON.stringify({ url }) });
			status.textContent = "Saved. Open New batch and refresh flags to update the cache.";
			const selected = selectedVerifier();
			if (selected?.id === verifierId) loadVerifiedFlags(true).catch(console.error);
		} catch (error) {
			status.textContent = error.message;
		}
	};
	const form = document.querySelector("#verifierForm");
	const registration = () => {
		const data = {
			name: form.querySelector("#regName").value.trim(),
			version: form.querySelector("#regVersion").value.trim(),
			image: form.querySelector("#regImage").value.trim(),
			platforms: new FormData(form).getAll("platforms"),
			max_cpu: Number(form.querySelector("#regCpu").value),
			max_memory_mb: Number(form.querySelector("#regMemory").value),
			max_timeout_seconds: Number(form.querySelector("#regTimeout").value),
		};
		const url = form.querySelector("#regDocsUrl").value.trim();
		if (url) data.documentation_url = url;
		return data;
	};
	const updateCommands = () => {
		const data = registration();
		const preview = document.querySelector("#registerCommands");
		if (!data.platforms.length) {
			preview.textContent = "Select at least one runner architecture.";
			return;
		}
		const name = data.name || "my-checker";
		const version = data.version || "1.0.0";
		const image = data.image || `verification/${name}:${version}`;
		if (!/^[a-z][a-z0-9_-]{0,39}$/.test(name) || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$/.test(version) || !/^verification\/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}$/.test(image)) {
			preview.textContent = "Enter a valid verifier name, version and image tag.";
			return;
		}
		const json = JSON.stringify({ ...data, name, version, image }).replaceAll("'", "\\u0027");
		preview.textContent = `docker build -t ${image} ./verifiers/${name}\n\ncurl -X POST http://localhost:8000/api/v1/admin/verifiers \\\n  -H 'X-API-Key: YOUR_ADMIN_KEY' \\\n  -H 'Content-Type: application/json' \\\n  -d '${json}'`;
	};
	form.addEventListener("input", updateCommands);
	updateCommands();
	form.onsubmit = async (event) => {
		event.preventDefault();
		const status = document.querySelector("#registerStatus");
		const payload = registration();
		if (!payload.platforms.length) {
			status.textContent = "Select at least one runner architecture.";
			return;
		}
		status.textContent = "Registering...";
		try {
			await api("/api/v1/admin/verifiers", { method: "POST", body: JSON.stringify(payload) });
			status.textContent = "Registered. The image must be present on each runner.";
			await loadVerifiers();
		} catch (error) {
			status.textContent = "Error: " + error.message;
		}
	};
}

document.querySelector("#copyBatchId").onclick = () => {
	if (activeJob) navigator.clipboard.writeText(activeJob);
};
document.querySelector("#copyReportCommand").onclick = () => {
	if (activeJob) navigator.clipboard.writeText(`curl -fsS "$VERIFY_URL/api/v1/jobs/${activeJob}/report" -H "X-API-Key: $VERIFY_API_KEY"`);
};

if (role === "admin") {
	let issued = "";
	document.querySelector("#copyIssuedKey").onclick = () => navigator.clipboard.writeText(issued);
	function showIssued(key) {
		issued = key;
		document.querySelector("#issuedKey").textContent = key;
		document.querySelector("#issuedKeyBox").hidden = false;
	}
	document.querySelector("#createUserForm").onsubmit = async (event) => {
		event.preventDefault();
		const message = document.querySelector("#newUserStatus");
		const name = document.querySelector("#newUserName").value.trim();
		const role = document.querySelector("#newUserRole").value;
		const days = document.querySelector("#newUserDays").value.trim();
		const payload = { name, role };
		if (days) payload.duration_hours = Number(days) * 24;
		try {
			const user = await api("/api/v1/admin/users", { method: "POST", body: JSON.stringify(payload) });
			showIssued(user.api_key);
			message.textContent = "Created " + user.name + ". Save the key now.";
			document.querySelector("#newUserName").value = "";
			await loadUsers();
		} catch (error) {
			message.textContent = error.message;
		}
	};
	window.loadUsers = async function () {
		const users = await api("/api/v1/admin/users");
		const table = document.querySelector("#users");
		table.replaceChildren();
		for (const user of users) {
			const row = el("tr");
			const account = el("td");
			account.append(el("strong", user.name), el("small", user.id));
			row.appendChild(account);
			appendCell(row, user.role);
			const access = el("td");
			access.append(statusLabel(user.access_status.toUpperCase()));
			row.appendChild(access);
			appendCell(row, user.expires_at ? new Date(user.expires_at).toLocaleString() : "Never");
			const controls = el("td");
			const manage = el("div");
			manage.className = "userActions";
			const change = (label, action) => {
				const button = el("button", label);
				button.type = "button";
				button.onclick = async () => {
					try {
						await action();
						await loadUsers();
					} catch (error) {
						alert(error.message);
					}
				};
				manage.appendChild(button);
			};
			if (user.name === "admin") {
				manage.appendChild(el("small", "Managed through server configuration"));
			} else if (user.active) {
				change("Extend", async () => {
					const days = prompt("Set access duration from now (days)", "30");
					if (days === null) return;
					if (!Number.isInteger(Number(days)) || Number(days) < 1) throw new Error("Enter a positive number of days");
					await api(`/api/v1/admin/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ duration_hours: Number(days) * 24 }) });
				});
				change("Rotate key", async () => {
					if (!confirm("Rotate API key for " + user.name + "? The old key will immediately stop working.")) return;
					const answer = await api(`/api/v1/admin/users/${user.id}/rotate-key`, { method: "POST" });
					showIssued(answer.api_key);
				});
				if (user.name !== document.body.dataset.username)
					change("Revoke", async () => {
						if (!confirm("Revoke access for " + user.name + "? This invalidates the API key.")) return;
						await api(`/api/v1/admin/users/${user.id}/revoke`, { method: "POST" });
					});
			} else {
				change("Enable", async () => {
					await api(`/api/v1/admin/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ active: true, duration_hours: 720 }) });
					alert("Account enabled for 30 days. Rotate its key before using it.");
				});
			}
			if (user.name !== document.body.dataset.username)
				change("Role", async () => {
					const role = prompt("Role: user, operator, admin", user.role);
					if (role === null) return;
					await api(`/api/v1/admin/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ role }) });
				});
			controls.appendChild(manage);
			row.appendChild(controls);
			table.appendChild(row);
		}
	};
}

if (role === "admin") {
	document.querySelector("#refreshFlags").onclick = () => loadVerifiedFlags(true);
}

async function inspectSelectedConfig() {
	const button = document.querySelector("#inspectConfig");
	const status = document.querySelector("#configReviewStatus");
	const target = document.querySelector("#configReviewResult");
	button.disabled = true;
	status.textContent = "Reading configuration...";
	target.hidden = true;
	try {
		const verifier = selectedVerifier();
		if (!verifier || !["tlc", "apalache"].includes(verifier.name)) throw new Error("Configuration preview is available for TLC and Apalache");
		const sourceType = document.querySelector("#sourceType").value;
		let source;
		if (sourceType === "builtin") source = { type: "builtin", name: document.querySelector("#builtinTest").value };
		if (sourceType === "github") source = githubSource();
		if (sourceType === "inline") {
			const contents = {};
			for (const [name, file] of files) contents[name] = await file.text();
			source = { type: "inline", files: contents };
		}
		const config =
			document
				.querySelector("#configs")
				.value.split(/[\n,]/)
				.map((x) => x.trim())
				.find(Boolean) || null;
		const verification = { entrypoint: document.querySelector("#entrypoint").value.trim(), config, tlc: { mode: document.querySelector("#tlcMode").value } };
		const result = await api("/api/v1/config/inspect", {
			method: "POST",
			body: JSON.stringify({
				source,
				verifier: {
					name: verifier.name,
					version: verifier.version,
				},
				verification,
			}),
		});
		target.replaceChildren();
		target.appendChild(el("h4", "Configuration: " + (result.config?.name || "None")));
		const issues = el("div");
		for (const item of result.issues || []) {
			const line = el("p", `${item.level.toUpperCase()}${item.line ? ` (line ${item.line})` : ""}: ${item.message}`);
			line.className = "configIssue " + item.level;
			issues.appendChild(line);
		}
		target.appendChild(issues);
		const checks = (result.checks || []).map((item) => item.kind + ": " + item.name);
		target.appendChild(el("p", checks.length ? checks.join(" - ") : "No named checks identified"));
		const pre = el("pre", result.config?.text || "No .cfg file selected");
		target.appendChild(pre);
		target.appendChild(el("p", result.note || "Static review only"));
		target.hidden = false;
		status.textContent = result.validity === "errors_detected" ? "Configuration has potential errors; review them before submitting." : "Static review completed. The verifier must still parse and validate the model.";
	} catch (error) {
		status.textContent = error.message;
	} finally {
		button.disabled = false;
	}
}

document.querySelector("#inspectConfig").onclick = inspectSelectedConfig;

if (role === "admin") {
	document.querySelector("#checkUpstream").onclick = async () => {
		const output = document.querySelector("#upstreamInfo");
		output.textContent = "Checking official release...";
		try {
			const data = await api(`/api/v1/admin/verifiers/${encodeURIComponent(document.querySelector("#upgradeVerifier").value)}/latest-release`);
			output.textContent = JSON.stringify(data, null, 2);
			if (data.upstream_tag) document.querySelector("#upgradeVersion").value = data.upstream_tag.replace(/^v/, "");
		} catch (error) {
			output.textContent = error.message;
		}
	};
	document.querySelector("#upgradeForm").onsubmit = async (event) => {
		event.preventDefault();
		const status = document.querySelector("#upgradeStatus");
		try {
			const id = document.querySelector("#upgradeVerifier").value;
			const response = await api(`/api/v1/admin/verifiers/${encodeURIComponent(id)}/upgrade`, {
				method: "POST",
				body: JSON.stringify({ version: document.querySelector("#upgradeVersion").value.trim(), image: document.querySelector("#upgradeImage").value.trim() }),
			});
			status.textContent = `Registered ${response.name} ${response.version}. Existing jobs are unchanged.`;
			await loadVerifiers();
		} catch (error) {
			status.textContent = error.message;
		}
	};
}

let policies = [];
let updateInterval = 86400;
const updateName = document.querySelector("#updateName");
const updateMode = document.querySelector("#updateMode");
const pinVersion = document.querySelector("#pinVersion");
const releaseNumber = document.querySelector("#releaseNumber");
const applyPolicy = document.querySelector("#applyPolicy");

function showUpdateError(error) {
	const output = document.querySelector("#updateError");
	output.hidden = false;
	output.textContent = error.message;
}

function showPolicy() {
	const name = updateName.value;
	const policy = policies.find((row) => row.name === name);
	const active = verifierData.find((row) => row.name === name && row.is_default);
	const state = document.querySelector("#updateState");
	const checked = policy?.checked_at ? " Last checked " + new Date(policy.checked_at).toLocaleString() : "";
	document.querySelector("#activeVersion").textContent = name ? "Current default - " + name + " " + (policy?.active_version || active?.version) : "Register a verifier to manage updates.";
	state.replaceChildren();
	if (policy) state.appendChild(statusLabel(policy.status));
	document.querySelector("#updateDetail").textContent = name ? (policy?.message || "Automatic updates are off.") + checked : "";
}

function showPolicyFields() {
	const pin = updateMode.value === "pinned";
	const install = pin && pinVersion.value === "@install";
	document.querySelector("#pinField").hidden = !pin;
	document.querySelector("#releaseField").hidden = !install;
	releaseNumber.required = install;
	applyPolicy.textContent = !pin ? "Save and check now" : install ? "Install and pin" : "Pin version";
	const interval = updateInterval % 3600 === 0 ? updateInterval / 3600 + " hours" : updateInterval + " seconds";
	const channel = updateMode.value === "rolling" ? "the TLAPS 1.6.0-pre archive" : "stable releases";
	document.querySelector("#updateHelp").textContent = !pin
		? `Check ${channel} every ${interval}. Idle runners build and test each update before it becomes the default.`
		: install
			? "Enter a release number without the v prefix. The default changes after a built-in test passes."
			: "Keep this version until you change it. Automatic checks will stop.";
}

function editPolicy() {
	const name = updateName.value;
	const policy = policies.find((row) => row.name === name);
	const versions = verifierData.filter((row) => row.name === name);
	const buildable = ["tlc", "quint", "apalache"].includes(name);
	updateMode.replaceChildren();
	option(updateMode, "pinned", "Pin a version");
	if (buildable) option(updateMode, "latest", "Automatic - latest stable");
	if (name === "tlaps") option(updateMode, "rolling", "Automatic - rolling prerelease");
	updateMode.value = policy?.mode || "pinned";
	pinVersion.replaceChildren();
	for (const row of versions) option(pinVersion, row.version, row.version);
	if (buildable) option(pinVersion, "@install", "Install a release");
	const version = policy?.version || versions.find((row) => row.is_default)?.version;
	const known = versions.some((row) => row.version === version);
	pinVersion.value = known ? version : "@install";
	releaseNumber.value = known ? "" : version || "";
	document.querySelector("#updateError").hidden = true;
	showPolicyFields();
	showPolicy();
}

async function loadPolicyStatus(reset = false) {
	const data = await api("/api/v1/admin/verifier-updates");
	policies = data.policies;
	updateInterval = data.interval_seconds;
	if (reset) {
		const existing = updateName.value;
		const names = new Set(verifierData.map((row) => row.name).filter((name) => name !== "memory-experiment"));
		updateName.replaceChildren();
		for (const name of names) option(updateName, name, name);
		if (names.has(existing)) updateName.value = existing;
		document.querySelector("#updateForm").hidden = !names.size;
		editPolicy();
	} else {
		showPolicy();
		if (policies.some((policy) => verifierData.some((row) => row.name === policy.name && row.is_default && row.version !== policy.active_version))) {
			await loadVerifiers();
		}
	}
}

if (role === "admin") {
	updateName.onchange = editPolicy;
	updateMode.onchange = showPolicyFields;
	pinVersion.onchange = showPolicyFields;
	document.querySelector("#updateForm").onsubmit = async (event) => {
		event.preventDefault();
		const body = { mode: updateMode.value };
		if (body.mode === "pinned") {
			body.install = pinVersion.value === "@install";
			body.version = body.install ? releaseNumber.value.trim() : pinVersion.value;
		}
		applyPolicy.disabled = true;
		document.querySelector("#updateError").hidden = true;
		try {
			await api("/api/v1/admin/verifier-updates/" + encodeURIComponent(updateName.value), {
				method: "PUT",
				body: JSON.stringify(body),
			});
			await loadPolicyStatus();
		} catch (error) {
			showUpdateError(error);
		} finally {
			applyPolicy.disabled = false;
		}
	};
	setInterval(() => {
		if (currentView === "verifiers") loadPolicyStatus().catch(showUpdateError);
	}, 5000);
}
