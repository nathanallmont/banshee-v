// Runs banshee-v's own bot engine, apart from the page, so the page never waits for it.
const given = new URL(import.meta.url).searchParams;
const at = (file) => new URL(`${file}?v=${given.get("v")}`, import.meta.url).href;
const home = new URL(`pyodide-${given.get("pyodide")}/`, import.meta.url).href;

const ready = (async () => {
  const engine = fetch(at("engine.zip")).then((answer) => {
    if (!answer.ok) throw new Error(`engine.zip: ${answer.status}`);
    return answer.arrayBuffer();
  });
  engine.catch(() => {}); // Said below, once Python is up.
  const { loadPyodide } = await import(`${home}pyodide.mjs`);
  const python = await loadPyodide({ indexURL: home, stdLibURL: at("python.zip") });
  python.unpackArchive(await engine, "zip");
  return python.pyimport("studio_host").StudioHost();
})();
ready.then(
  () => postMessage({ state: "ready" }),
  (err) => {
    console.error(err);
    postMessage({ state: "failed" });
  },
);

onmessage = async ({ data }) => {
  const host = await ready;
  let text = '{"ok":false,"message":"That did not work. Try again."}';
  try {
    text = await host.answer(data.what, data.text);
  } catch (err) {
    console.error(err);
  }
  postMessage({ text });
};
