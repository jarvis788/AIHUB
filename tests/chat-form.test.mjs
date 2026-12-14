// Exercise form submission without a browser, OS input or access to the shared Hub.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const js = readFileSync(new URL("../server/static/app.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../server/static/index.html", import.meta.url), "utf8");

function load(online = true) {
  const elements = Object.create(null);
  const requests = [];
  const get = id => elements[id] ??= {
    isConnected:true, files:[], querySelectorAll:()=>[], appendChild(){}, click(){},
    classList:{add(){}, remove(){}, toggle(){}, contains(){return false;}},
  };
  const scope = {
    document: {
      getElementById:get, querySelectorAll:()=>[], querySelector:get, createElement:get,
    },
    location:{protocol:"http:",host:"fixture.invalid"}, WebSocket:class {}, setTimeout(){},
    fetch:async (url, options) => {
      requests.push({url, options});
      assert.ok(["/api/uploads", "/api/new-chat"].includes(url));
      const response = url === "/api/uploads"
        ? {name:"现场.png",url:"/uploads/00112233445566.png",is_image:true}
        : {deliveries:[{state:"opening_chat", detail:"登记中"}]};
      return {ok:true,text:async()=>JSON.stringify(response)};
    },
  };
  runInNewContext(js + "\nthis.testState=state;", scope);
  Object.assign(scope.testState, {
    projects:[{id:"demo-app",name:"Demo App",win_path:"C:\\Projects\\DemoApp"},{id:"other",name:"另一个项目"}],
    hosts:[{host_id:"WIN",online,metrics:{new_chat:online}}],connectedDaemons:online?["WIN"]:[],
    selectedAgentId:"old", agents:[{id:"old",project_id:"demo-app",host:"WIN",status:"idle"}],
  });
  get("btnNewChat").onclick();
  return { get, requests, submit:()=>get("chatForm").onsubmit({preventDefault(){}}) };
}

test("new chat button, correct project scope and disabled state on unavailable Windows", async () => {
  assert.match(html, /id="btnNewChat"/);
  const {get,submit,requests} = load(false);
  assert.equal(get("chatSend").disabled,true);
  assert.match(get("modalBody").innerHTML, /value="demo-app" selected/);
  assert.doesNotMatch(get("modalBody").innerHTML, /另一个项目/);
  await submit();
  assert.equal(requests.length,0);
});

test("form uploads first, prevents double submit and never targets the selected old card", async () => {
  const {get,submit,requests} = load();
  get("chatTitle").value = " 界面审阅 ";
  get("chatBody").value = "看一下附件";
  get("chatFiles").files = [{name:"现场.png"}];
  get("chatProject").value = "demo-app";
  await Promise.all([submit(),submit()]);
  assert.deepEqual(requests.map(r=>r.url),["/api/uploads","/api/new-chat"]);
  assert.deepEqual(JSON.parse(requests[1].options.body), {
    title:"界面审阅",body_md:"看一下附件",project_id:"demo-app",
    attachments:[{name:"现场.png",url:"/uploads/00112233445566.png",is_image:true}],
  });
  assert.equal(get("chatHint").textContent,"正在请求新会话…");
});
