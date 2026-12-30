from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .web_console_extensions import make_console_handler as make_extended_console_handler
from .web_console_humanized import _humanize_resident_html
from .web_console_summary import _summarize_html


_STORY_HELPERS = r"""
const STORY_SOCIAL_FACTS=new Set(['social.interacted','social.rumor_shared','social.helped','social.requested','social.request_resolved','social.confronted','social.repaid','obligation.created','obligation.fulfilled','obligation.defaulted']);
const STORY_INTERNAL_FACTS=new Set(['motivation.considered','motivation.selected']);
const STORY_RATIONS=new Map([
  ['social.food_promised',['约定分粮','Ration promised']],
  ['social.promise_kept',['如约分粮','Promise kept']],
  ['social.promise_broken',['失约','Promise broken']],
  ['social.promise_repaired',['补上欠粮','Promise repaired']],
  ['social.promise_mediated',['旁人解围','Witness intervened']],
  ['social.promise_disputed',['失约争议','Promise disputed']],
  ['social.promise_forgiven',['谅解','Forgiveness']],
  ['social.promise_lapsed',['约定作罢','Promise lapsed']]
]);
for(const key of STORY_RATIONS.keys()) STORY_SOCIAL_FACTS.add(key);
STORY_SOCIAL_FACTS.add('work.awarded');
// Private experiences have their own rendering path. Do not include them in
// shared activity, or repeat them in memory and belief lists.
const STORY_PRIVATE_FACTS=new Set([
  'life.adopted','life.progressed','life.reconsidered','life.fulfilled',
  'confidence.formed','confidence.shared','bond.changed','choice.weighed','choice.reflected','work.choice',
  'partnership.choice','partnership.formed','partnership.settled','partnership.dissolved'
]);
for(const kind of STORY_PRIVATE_FACTS) UI_TECHNICAL_FACTS.add(kind);
function storyPrivateEvent(e){
  const p=e.payload||{};
  return STORY_PRIVATE_FACTS.has(e.event_type)||STORY_PRIVATE_FACTS.has(p.fact_type)
    ||STORY_PRIVATE_FACTS.has(p.content?.fact_type)
    ||(['entity.component_set','entity.component_removed'].includes(e.event_type)
      &&['secrets','aspiration','initial_life_goal','partnerships','partnership_estates'].includes(p.component));
}
function storyWorkChoice(p){
  const zh=lang==='zh', other=actorLabel(p.target_id)||(zh?'别人':'another resident');
  const plan={
    compete:['我决定争取这班活。','I decided to apply for this shift.'],
    team:[`我愿意和${other}搭伙。`,`I was willing to work with ${other}.`],
    yield:[`我决定让${other}先去争这班活。`,`I stood aside for ${other}.`]
  }[p.choice]?.[zh?0:1];
  const reason={
    need:['我眼下缺粮。','I needed food.'],
    reserve:['我想多存点粮。','I wanted to save some food.'],
    ambition:['我想争取这份收入。','I wanted the extra income.'],
    loyalty:['我顾念彼此的交情。','Our friendship mattered to me.'],
    trust:['我信得过对方。','I trusted them.'],
    reciprocity:['我还记着以前的人情。','I remembered an earlier favor.'],
    grievance:['我还记着那笔旧怨。','I still held a grudge.'],
    setback:['我记得上次落空的经历。','I remembered missing out before.']
  }[p.reason]?.[zh?0:1];
  return [reason,plan,...storyWorkCosts(p)].filter(Boolean).join(' ');
}
function storyWorkCosts(p){
  const zh=lang==='zh', cost=[];
  if(p.fatigue_cost) cost.push((zh?'疲劳 +':'Fatigue +')+p.fatigue_cost);
  if(p.forgone?.quantity>0){
    const resource=resourceLabel(p.forgone.resource);
    cost.push(zh?`本行少产 ${p.forgone.quantity} 份${resource}`:`Gave up ${p.forgone.quantity} ${resource} from my usual work`);
  }
  return cost;
}
function storyPartnershipChoice(p){
  const zh=lang==='zh', other=actorLabel(p.target_id);
  const decision={
    invest:[`我愿意出一份粮和${other}合伙。`,`I was willing to put in one ration and partner with ${other}.`],
    work:['我打算去合种的地里干活。','I planned to work our shared plot.'],
    outside:['我打算另做别的活。','I planned to work elsewhere.'],
    rest:['我想歇一歇。','I wanted to rest.'],
    leave:['我想散伙。','I wanted to end the partnership.']
  }[p.action]?.[zh?0:1];
  const reason={
    trust:['我信得过对方。','I trusted them.'],
    cooperation:['我记得以前一起干活的经历。','I remembered working together.'],
    need:['我想补些口粮。','I wanted to replenish my supplies.'],
    reserve:['我想多留点余粮。','I wanted to save some food.'],
    care:['我想照应对方。','I wanted to help them.'],
    reciprocity:['我还记着以前的人情。','I remembered a past favor.'],
    fatigue:['我眼下体力不支。','I lacked the strength to work.'],
    alternative:['我看中了别的活计。','I saw another opportunity.'],
    distance:['我不在合伙的地方。','I was away from our plot.'],
    imbalance:['我觉得付出和所得不相称。','I felt our contributions and shares were out of balance.'],
    distrust:['我信不过对方。','I did not trust them.'],
    independence:['我想自己做主。','I wanted independence.'],
    upkeep:['我担心仓里的粮受潮。','I was concerned about spoilage.'],
    solidarity:['我想和对方一起担着。','I wanted to share the burden.']
  }[p.reason]?.[zh?0:1];
  const request=p.surplus?(zh?'我想从余粮中领回自己挣的一份。':'I asked to take an earned ration from our surplus.')
    :p.request?(zh?`我想领 ${p.request} 份粮。`:`I asked for ${p.request} ration${p.request===1?'':'s'}.`):'';
  return [reason,decision,request,...storyWorkCosts(p)].filter(Boolean).join(' ');
}
function storyPartnershipAccount(type,p){
  const zh=lang==='zh', pair=ids=>ids.map(actorLabel).join(zh?'和':' and ');
  const stock=zh?`共存 ${p.stock} 份粮`:`Shared stock · ${p.stock} rations`;
  if(type==='partnership.formed') return [
    zh?'两人合伙，各出一份粮。':'We formed a partnership and put in one ration each.',stock
  ];
  if(type==='partnership.dissolved'){
    const who=pair(p.initiators);
    return [
      who?(zh?`${who}提出散伙。`:`${who} proposed closing the partnership.`):'',
      zh?'合伙结束。':'The partnership ended.',
      ...p.members.map(k=>zh?`${actorLabel(k)}分得 ${p.payouts[k]} 份粮`:`${actorLabel(k)} · final share ${p.payouts[k]}`),
      stock
    ].filter(Boolean);
  }
  const workers=pair(p.workers)||(zh?'无人':'Nobody');
  const lines=[zh?`${workers}出力，收成 ${p.harvest} 份粮。`:`${workers} worked. Harvest · ${p.harvest} rations`];
  if(p.spoiled) lines.push(zh?`无人照看，损耗 ${p.spoiled} 份粮。`:`Spoilage while unattended · ${p.spoiled} rations`);
  for(const id of p.members){
    const name=actorLabel(id), wanted=p.requests[id], got=p.payouts[id];
    let entry=zh?`${name}想领 ${wanted} 份，实领 ${got} 份`:`${name} · requested ${wanted}, received ${got}`;
    if(p.refused.includes(id)) entry+=zh?'，多领一份未获同意':' · extra ration declined';
    else if(p.supported.includes(id)) entry+=zh?'，对方同意多领一份':' · extra ration approved';
    if(wanted||got) lines.push(entry);
  }
  lines.push(stock);
  for(const id of p.members){
    lines.push(zh?`${actorLabel(id)}累计出力 ${p.labor[id]} 回，领粮 ${p.drawn[id]} 份`:`${actorLabel(id)} · total turns worked ${p.labor[id]}, rations drawn ${p.drawn[id]}`);
  }
  return lines;
}
function storyPartnershipBooks(books,id,turn){
  if(!books.size) return '';
  const zh=lang==='zh';
  const rows=[...books.values()].sort((a,b)=>b.tick-a.tick).map(({tick,choice,account,type})=>{
    const p=account||choice;
    const other=actorLabel(p.members.find(k=>k!==id));
    let body=`<span class="tag">${esc(turn(tick))}</span> <strong>${esc(other)} · ${esc(placeLabel(p.location_id))}</strong>`;
    if(choice) body+=`<div class="knowledge-copy">${esc(storyPartnershipChoice(choice))}</div>`;
    if(account) body+=storyPartnershipAccount(type,account).map(line=>`<div>${esc(line)}</div>`).join('');
    return `<div class="item">${body}</div>`;
  });
  const earlier=rows.length>3?`<details><summary>${zh?'更早的合伙记录':'Earlier partnership records'} · ${rows.length-3}</summary><div class="item-list">${rows.slice(3).join('')}</div></details>`:'';
  return `<div class="section-title">${zh?'合伙 · 两人的账':'Partnership · Shared account'}</div><div class="item-list">${rows.slice(0,3).join('')}</div>${earlier}`;
}
function storyWorkAward(p){
  const zh=lang==='zh', workers=p.workers||[], each=p.pay/workers.length;
  const who=workers.map(actorLabel).join(zh?'和':' and ');
  const pieces=[`${placeLabel(p.location_id)} · ${p.site}`];
  const yielded=Object.entries(p.yielded||{});
  for(const [giver,other] of yielded.slice(0,3)){
    pieces.push(zh?`${actorLabel(giver)}让${actorLabel(other)}先去争这班活。`:`${actorLabel(giver)} stood aside for ${actorLabel(other)}.`);
  }
  if(yielded.length>3) pieces.push(zh?`另有 ${yielded.length-3} 人退出。`:`${yielded.length-3} others stepped aside.`);
  if(workers.length===2) pieces.push(zh?`${who}搭伙做完，各得 ${each} 份粮。`:`${who} worked together and earned ${each} food rations each.`);
  else pieces.push(zh?`${who}接到这班活，挣了 ${p.pay} 份粮。`:`${who} took the shift and earned ${p.pay} food rations.`);
  const missed=(p.contenders||[]).filter(id=>!workers.includes(id));
  if(missed.length){
    const shown=missed.slice(0,3);
    if(missed.includes(selectedActor)&&!shown.includes(selectedActor)) shown[2]=selectedActor;
    let people=shown.map(actorLabel).join(zh?'、':', ');
    if(missed.length>3) people+=zh?`等 ${missed.length} 人`:` and ${missed.length-3} others`;
    pieces.push(zh?`${people}没接到活。`:`${people} missed out.`);
  }
  if(p.remaining===0) pieces.push(zh?'这是最后一班。':'That was the last shift.');
  else pieces.push(zh?`还剩 ${p.remaining} 班。`:`Shifts left · ${p.remaining}`);
  return pieces.join(' ');
}
function storyOwnShift(result,id){
  const zh=lang==='zh', workers=result.workers;
  if(workers.includes(id)){
    const partner=workers.find(key=>key!==id);
    if(partner) return zh?`和${actorLabel(partner)}搭伙，各得 ${result.pay/2} 份粮`:`Worked with ${actorLabel(partner)} for ${result.pay/2} rations each`;
    return zh?`接到活，挣了 ${result.pay} 份粮`:`Earned ${result.pay} rations`;
  }
  if(result.yielded?.[id]) return zh?'退出竞争':'Stepped aside';
  return result.contenders.includes(id)?(zh?'没接到活':'Missed out'):'';
}
function storyOption(option){
  const other=actorLabel(option.target_id)||(lang==='zh'?'邻居':'a neighbor');
  const place=placeLabel(option.location_id)||(lang==='zh'?'别处':'another place');
  return {
    reciprocity:[`把欠${other}的那份还上`,`repay ${other}`],
    security:[`向${other}借粮`,`ask ${other} for food`],
    care:[`分点粮给${other}`,`give ${other} some food`],
    belonging:[`找${other}聊聊`,`talk to ${other}`],
    status:[`找${other}理论`,`confront ${other}`],
    curiosity:[`去${place}看看`,`visit ${place}`]
  }[option.motivation]?.[lang==='zh'?0:1]||'';
}
function storyConsequence(key,p){
  const zh=lang==='zh';
  const other=actorLabel((key==='missed_deadline'?p.alternative:p.chosen).target_id)||(zh?'对方':'my neighbor');
  return {
    first_visit:[`我头一回到了${placeLabel(p.chosen.location_id)}。`,`I visited ${placeLabel(p.chosen.location_id)} for the first time.`],
    entrusted:[`${other}向我说了心里话。`,`${other} confided in me.`],
    missed_deadline:[`我没能按时还上欠${other}的那份。`,`I missed the deadline to repay ${other}.`],
    aid_repaid:[`${other}还了这份人情。`,`${other} returned the favor.`],
    aid_unreturned:[`到了期限，${other}还没还这份人情。`,`${other} did not return the favor by the deadline.`],
    request_rejected:[`${other}拒绝了我的借粮请求。`,`${other} refused my request for food.`],
    debt_honored:[`这笔欠账，我按时还给了${other}。`,`I repaid ${other} on time.`]
  }[key]?.[zh?0:1];
}
function storyChoices(choices,turn){
  const zh=lang==='zh', rows=[];
  // A choice can have several consequences. Link by the decision itself, never
  // by proximity in the activity feed or through another person's knowledge.
  for(const entry of [...choices.values()].reverse()){
    if(!entry.decision) continue;
    const {tick,p}=entry.decision;
    const chosen=storyOption(p.chosen), alternative=storyOption(p.alternative);
    if(!chosen||!alternative) continue;
    let body=`<span class="tag">${esc(turn(tick))}</span> <strong>${zh?'我决定先':'I decided to '}${esc(chosen)}${zh?'。':'.'}</strong>`;
    body+=`<div>${zh?'当时我也想':'I also wanted to '}${esc(alternative)}${zh?'。':'.'}</div>`;
    if(p.lesson){
      const prior=choices.get(p.lesson.choice_id)?.decision;
      const motive=zh&&p.lesson.motivation==='reciprocity'?'守信':storyMotivationLabel(p.lesson.motivation);
      const when=p.lesson.tick;
      if(prior&&prior.tick<=when&&when<tick&&motive){
        const memory=storyConsequence(p.lesson.reason,prior.p)||'';
        const recalled=zh?`想起${turn(when)}，${memory}这次我更看重${motive}。`:`Remembering ${turn(when)} · ${memory} I gave more weight to ${motive}.`;
        body+=`<div class="hint">${esc(recalled)}</div>`;
        if(p.lesson.changed) body+=`<div>${zh?'这段经历让我改了主意。':'That memory changed my decision.'}</div>`;
      }
    }
    for(const reflection of entry.reflections){
      const {reason:key,feeling}=reflection.p;
      const reason=storyConsequence(key,p);
      if(!reason) continue;
      const feelingText=feeling==='regret'?(zh?'有些后悔':'Regret'):(zh?'更加坚定':'Renewed resolve');
      body+=`<div class="knowledge-copy"><span class="tag">${esc(turn(reflection.tick))}</span> ${feelingText} · ${esc(reason)}</div>`;
    }
    rows.push(`<div class="item">${body}</div>`);
  }
  if(!rows.length) return '';
  const limit=3;
  const earlier=rows.length>limit?`<details><summary>${zh?'更早的取舍':'Earlier choices'} · ${rows.length-limit}</summary><div class="item-list">${rows.slice(limit).join('')}</div></details>`:'';
  return `<div class="section-title">${zh?'两难与取舍':'Difficult choices'}</div><div class="item-list">${rows.slice(0,limit).join('')}</div>${earlier}`;
}
function storyLifeSection(a){
  // Only use this resident's own observations. A listener may know a secret
  // without knowing whether anyone else heard it too.
  const id=a?.actor_id;
  if(!id||id!==selectedActor) return '';
  const zh=lang==='zh', goal=a.entity?.components?.aspiration;
  const title=k=>({
    security:['存下口粮（已扣欠粮）','Build food reserves after debts'],
    belonging:['结交信得过的朋友','Build trusted friendships'],
    care:['分粮帮助他人','Give food to others'],
    discovery:['走访不同地方','Visit different places'],
    standing:['守信立足','Keep commitments']
  }[k]?.[zh?0:1]||k);
  const turn=n=>zh?`第 ${n} 回合`:`Turn ${n}`;
  const changes=[], secrets=[], choices=new Map(), work=[], awards=new Map(), books=new Map();
  for(const o of a.observations||[]){
    if(o.observer_id!==id||(!STORY_PRIVATE_FACTS.has(o.fact_type)&&o.fact_type!=='work.awarded')) continue;
    const {type,actorId,payload:p}=uiFactEnvelope(o.data,o.fact_type);
    let line='';
    if(type.startsWith('partnership.')){
      if(!p.members?.includes(id)||!p.partnership_id||type!==o.fact_type) continue;
      if(type==='partnership.choice'&&actorId!==id) continue;
      // A choice may be observed after its outcome, or have no matching account.
      const key=`${o.tick}/${p.partnership_id}`, row=books.get(key)||{tick:o.tick};
      if(type==='partnership.choice') row.choice=p;
      else {row.type=type;row.account=p;}
      books.set(key,row);
    }else if(actorId===id&&type==='work.choice'){
      work.push({tick:o.tick,p});
      if(work.length>3) work.shift();
    }else if(type==='work.awarded'){
      // Observations in one turn are ordered by observation ID, not cause.
      const result=storyOwnShift(p,id);
      if(result) awards.set(`${o.tick}/${p.location_id}`,result);
    }else if(actorId===id&&(type==='choice.weighed'||type==='choice.reflected')&&p.choice_id){
      const entry=choices.get(p.choice_id)||{reflections:[]};
      if(type==='choice.weighed'&&p.chosen&&p.alternative) entry.decision={tick:o.tick,p};
      if(type==='choice.reflected') entry.reflections.push({tick:o.tick,p});
      // Show the latest reflection even when the original choice is much older.
      choices.delete(p.choice_id);
      choices.set(p.choice_id,entry);
    }else if(type==='confidence.formed'&&actorId===id&&p.owner_id===id){
      line=zh?'自己的秘密':'Personal secret';
    }else if(type==='confidence.shared'&&actorId&&p.target_id){
      if(actorId===id) line=zh?`向${actorLabel(p.target_id)}倾诉`:`Confided in ${actorLabel(p.target_id)}`;
      else if(p.target_id===id) line=zh?`${actorLabel(actorId)}私下告诉我`:`${actorLabel(actorId)} confided in me`;
    }else if(actorId===id&&type==='life.reconsidered'){
      const before=p.previous_kind?title(p.previous_kind)+' → ':'';
      line=(zh?'改变志向 · ':'Changed course · ')+before+title(p.kind);
    }else if(actorId===id&&type==='life.fulfilled'){
      line=(zh?'达成目标 · ':'Achieved · ')+title(p.kind);
    }else if(actorId===id&&type==='bond.changed'&&p.other_id){
      const shifts=[['trust',zh?'信任':'trust'],['affinity',zh?'亲近':'affinity'],['grievance',zh?'怨气':'grievance']]
        .map(([key,label])=>[label,Number(p[key+'_delta'])])
        .filter(([,v])=>Number.isFinite(v)&&v)
        .map(([label,v])=>`${label} ${v>0?'+':''}${v}`);
      const reason=p.reason==='confidence.shared'?(zh?'私下倾诉':'Confided')
        :p.reason==='work.awarded'?(zh?'短工分配':'Shift allocation')
        :p.reason==='partnership.settled'?(zh?'合伙结算':'Partnership settlement')
        :p.reason==='social.helped'?(zh?'得到帮助':'Received help')
        :p.reason==='social.repaid'?(zh?'对方还了人情':'Repaid')
        :STORY_RATIONS.get(p.reason)?.[zh?0:1];
      if(shifts.length) line=[reason,(zh?'我对':'Towards ')+actorLabel(p.other_id),...shifts].filter(Boolean).join(' · ');
    }
    if(!line) continue;
    const head=`<span class="tag">${esc(turn(o.tick))}</span> ${esc(line)}`;
    if(type.startsWith('confidence.')){
      secrets.push(`<div class="item">${head}<div class="knowledge-copy">${esc(p.text)}</div></div>`);
    }else changes.push(`<div class="item">${head}</div>`);
  }
  let html='';
  if(goal){
    const done=goal.status==='fulfilled';
    const state=done?(zh?'已达成':'Achieved'):(zh?'进行中':'In progress');
    html+=`<div class="section-title">${zh?'人生目标':'Life goal'}</div><div class="item"><div class="knowledge-meta"><strong>${esc(title(goal.kind))}</strong><span class="tag">${state}</span></div>${esc(goal.progress)} / ${esc(goal.target)}</div>`;
  }
  html+=storyPartnershipBooks(books,id,turn);
  if(work.length){
    const rows=work.reverse().map(({tick,p})=>{
      const result=awards.get(`${tick}/${p.location_id}`);
      return `<div class="item"><span class="tag">${esc(turn(tick))}</span> <strong>${esc(p.site)}</strong><div class="knowledge-copy">${esc(storyWorkChoice(p))}</div><div>${esc(result)}</div></div>`;
    });
    html+=`<div class="section-title">${zh?'短工 · 我的取舍':'My work decisions'}</div><div class="item-list">${rows.join('')}</div>`;
  }
  html+=storyChoices(choices,turn);
  if(changes.length) html+=`<div class="section-title">${zh?'近来的转变':'Recent changes'}</div><div class="item-list">${changes.slice(-4).reverse().join('')}</div>`;
  if(secrets.length) html+=`<details><summary>${zh?'秘密与倾诉':'In confidence'} · ${secrets.length}</summary><div class="item-list">${secrets.reverse().join('')}</div></details>`;
  return html;
}
let storyViewVersion=0;
function beginStoryView(id){
  // Clear the former viewpoint immediately, even if the next request fails.
  selectedActor=id;
  narratorData=null;
  $('actorPanel').textContent='';
  $('actorPanelHint').textContent=t('actorPanelHint');
  $('narrativeBox').textContent='';
  $('narratorRaw').textContent='';
  $('narratorRaw').closest('details').open=false;
  // The full raw timeline belongs to the operator's omniscient view.
  const audit=$('eventsRaw').closest('details');
  audit.open=false;
  audit.hidden=!!id&&overviewData?.summary?.flags?.character_lives===true;
  $('eventsRaw').textContent=audit.hidden?'':fmt(eventsData);
  if(id&&overviewData?.summary?.flags?.work_sites) renderEvents(eventsData);
  return ++storyViewVersion;
}
function storyRoleTag(role){
  const roles={protagonist:['主角','Protagonist'],supporting:['配角','Supporting'],background:['背景人物','Background']};
  return Object.hasOwn(roles,role)?` <span class="tag">${esc(roles[role][lang==='zh'?0:1])}</span>`:'';
}
function storyRationLine(type,p){
  const zh=lang==='zh';
  const giver=actorLabel(p.giver_id), friend=actorLabel(p.promised_id);
  if(!giver||!friend) return '';
  const other=actorLabel(p.competing_id), witness=actorLabel(p.mediator_id);
  if(type==='social.food_promised') return zh?`${giver}答应在第 ${p.due_tick} 回合给${friend}一份粮。`:`${giver} promised ${friend} a ration for turn ${p.due_tick}.`;
  if(type==='social.promise_kept'){
    if(p.reason==='enough_for_both'&&other) return zh?`${giver}有了足够的余粮，给${friend}和${other}各分了一份。`:`${giver} had enough to give one ration each to ${friend} and ${other}.`;
    return zh?`${giver}把约好的那份粮交给了${friend}。`:`${giver} gave ${friend} the promised ration.`;
  }
  if(type==='social.promise_broken'){
    if(p.reason==='more_urgent_claim'&&other) return zh?`${giver}把粮给了更急需的${other}，${friend}没等到答应的那一份。`:`${giver} gave the ration to ${other}, whose need was more urgent. ${friend} went without the promised share.`;
    return zh?`${giver}自己也需要留粮，没能按约分给${friend}。`:`${giver} needed to keep food and could not honor the promise to ${friend}.`;
  }
  if(type==='social.promise_repaired') return zh?`${giver}又有了余粮，补给${friend}一份。`:`${giver} had food to spare again and made good on the promise to ${friend}.`;
  if(type==='social.promise_mediated'&&witness) return zh?`${witness}看见${giver}失约，拿出自己的粮，分给${friend}一份。`:`${witness} saw ${giver} break the promise and gave ${friend} a ration from their own stores.`;
  if(type==='social.promise_disputed') return zh?`${friend}已经当面质问过${giver}，那份粮仍没补上。`:`${friend} confronted ${giver}. The promised ration is still missing.`;
  if(type==='social.promise_forgiven') return zh?`${friend}原谅了失约的${giver}。`:`${friend} forgave ${giver} for breaking the promise.`;
  if(type==='social.confronted'&&p.reason==='broken_promise') return zh?`${friend}当面质问${giver}为什么失约。`:`${friend} confronted ${giver} about the broken promise.`;
  if(type==='social.promise_lapsed'){
    if(p.reason==='need_met') return zh?`${friend}不再需要这份粮，和${giver}的约定就此作罢。`:`${friend} no longer needed food from ${giver}. The promise lapsed.`;
    return zh?`${giver}和${friend}未能在约定地点碰面，分粮的事就此作罢。`:`${giver} and ${friend} did not meet at the agreed location. The promise lapsed.`;
  }
  return '';
}
function storyTraitLabel(key){
  if(lang!=='zh') return key;
  return {sociability:'合群',generosity:'慷慨',assertiveness:'强势',risk_tolerance:'冒险',security:'安全感',belonging:'归属感',status:'地位欲',wealth:'财富欲',curiosity:'好奇心'}[key]||key;
}
function storyMotivationLabel(key){
  if(lang!=='zh') return key||'';
  return {security:'安全',care:'关怀',belonging:'归属',status:'地位',wealth:'财富',curiosity:'好奇',reciprocity:'人情'}[key]||key||'';
}
function storyProfileSection(a){
  const c=a?.entity?.components||{};
  const personality=c.personality||{};
  const drives=c.drives||{};
  const traits=Object.entries(personality).map(([k,v])=>`<span class="tag">${esc(storyTraitLabel(k))} ${esc(v)}</span>`).join('');
  const wants=Object.entries(drives).map(([k,v])=>`<span class="tag">${esc(storyTraitLabel(k))} ${esc(v)}</span>`).join('');
  if(!traits&&!wants) return `<div class="section-title">${lang==='zh'?'性格与长期欲望':'Character & drives'}</div><div class="item">${lang==='zh'?'首次运行后，人物会形成稳定的性格与长期欲望。':'Stable personality and drives will materialize after the first turn.'}</div>`;
  return `<div class="section-title">${lang==='zh'?'性格与长期欲望':'Character & drives'}</div><div class="item"><div class="knowledge-meta"><strong>${lang==='zh'?'性格':'Personality'}</strong></div><div class="chips">${traits||'—'}</div><div class="knowledge-meta" style="margin-top:10px"><strong>${lang==='zh'?'长期欲望':'Long-term drives'}</strong></div><div class="chips">${wants||'—'}</div></div>`;
}
function storyBondLabel(b){
  if((b.grievance??0)>=24||(b.affinity??0)<=-35) return lang==='zh'?'仇敌':'Enemy';
  if((b.grievance??0)>=8||(b.affinity??0)<=-12) return lang==='zh'?'对手':'Rival';
  if((b.trust??0)>=28&&(b.affinity??0)>=16) return lang==='zh'?'盟友':'Ally';
  if((b.affinity??0)>=20&&(b.trust??0)>=10) return lang==='zh'?'朋友':'Friend';
  if((b.interactions??0)>=2) return lang==='zh'?'熟人':'Acquaintance';
  return lang==='zh'?'陌生人':'Stranger';
}
function storyObligationStatus(status){
  if(lang!=='zh') return status||'';
  return {open:'待兑现',fulfilled:'已兑现',defaulted:'已失约'}[status]||status||'';
}
function storySocialStructureSection(a){
  const bonds=[...(a?.social_bonds||[])].filter(b=>(b.interactions??0)>0||(b.trust??0)!==0||(b.affinity??0)!==0||(b.grievance??0)!==0).slice(0,10);
  const owed=[...(a?.obligations_as_debtor||[])].slice(0,8);
  const receivable=[...(a?.obligations_as_creditor||[])].slice(0,8);
  if(!bonds.length&&!owed.length&&!receivable.length) return '';
  const bondRows=bonds.map(b=>`<div class="item"><div class="knowledge-meta"><strong>${esc(actorLabel(b.other_id)||b.other_id)}</strong><span class="tag">${esc(storyBondLabel(b))}</span></div><span class="hint">${lang==='zh'?'亲近':'Affinity'} ${valueOrDash(b.affinity)} · ${lang==='zh'?'信任':'Trust'} ${valueOrDash(b.trust)} · ${lang==='zh'?'怨气':'Grievance'} ${valueOrDash(b.grievance)}</span></div>`).join('');
  const debtRows=owed.map(o=>`<div class="item"><div class="knowledge-meta"><strong>${lang==='zh'?'欠':'Owe'} ${esc(actorLabel(o.creditor_id)||o.creditor_id)}</strong><span class="tag">${esc(storyObligationStatus(o.status))}</span></div><span class="hint">${valueOrDash(o.quantity)} ${esc(resourceLabel(o.resource||'food'))} · ${lang==='zh'?'期限第':'due tick'} ${valueOrDash(o.due_tick)} ${lang==='zh'?'回合':''}</span></div>`).join('');
  const creditRows=receivable.map(o=>`<div class="item"><div class="knowledge-meta"><strong>${esc(actorLabel(o.debtor_id)||o.debtor_id)} ${lang==='zh'?'欠我':'owes me'}</strong><span class="tag">${esc(storyObligationStatus(o.status))}</span></div><span class="hint">${valueOrDash(o.quantity)} ${esc(resourceLabel(o.resource||'food'))} · ${lang==='zh'?'期限第':'due tick'} ${valueOrDash(o.due_tick)} ${lang==='zh'?'回合':''}</span></div>`).join('');
  let html=`<div class="section-title">${lang==='zh'?'社会关系与人情':'Social bonds & obligations'}</div>`;
  if(bondRows) html+=`<div class="item-list">${bondRows}</div>`;
  if(debtRows) html+=`<div class="section-title">${lang==='zh'?'我欠的人情':'What I owe'}</div><div class="item-list">${debtRows}</div>`;
  if(creditRows) html+=`<div class="section-title">${lang==='zh'?'别人欠我的':'What others owe me'}</div><div class="item-list">${creditRows}</div>`;
  return html;
}
function storyGoals(items){
  const goals=[...(items||[])];
  goals.sort((a,b)=>((a.status==='active'?0:1)-(b.status==='active'?0:1))||((b.created_tick??0)-(a.created_tick??0))||((b.priority??0)-(a.priority??0)));
  return goals.slice(0,12);
}
const _storyBaseGoalLabel=uiGoalLabel;
uiGoalLabel=function(type){
  const labels={request_resource:'寻求帮助',help_resident:'帮助他人',strengthen_relationship:'经营关系',confront_rival:'面对矛盾',explore_location:'探索地点',repay_obligation:'兑现人情'};
  if(lang==='zh'&&labels[type]) return labels[type];
  return _storyBaseGoalLabel(type);
};
const _storyBaseActionLabel=uiActionLabel;
uiActionLabel=function(type){
  const labels={request_resource:'向人求助',help_resident:'主动帮助',socialize:'交谈相处',confront:'正面交涉',repay_obligation:'归还人情'};
  if(lang==='zh'&&labels[type]) return labels[type];
  return _storyBaseActionLabel(type);
};
const _storyBaseFactType=uiFactType;
uiFactType=function(type){
  if(STORY_RATIONS.has(type)) return STORY_RATIONS.get(type)[lang==='zh'?0:1];
  const labels={'social.interacted':'交往','social.rumor_shared':'交换消息','social.helped':'主动帮助','social.requested':'提出请求','social.request_resolved':'请求结果','social.confronted':'发生争执','social.repaid':'兑现人情','obligation.created':'形成承诺','obligation.fulfilled':'履约','obligation.defaulted':'失约'};
  if(lang==='zh'&&labels[type]) return labels[type];
  return _storyBaseFactType(type);
};
const _storyBaseFactSentence=uiFactSentence;
uiFactSentence=function(value,fallbackType){
  const f=uiFactEnvelope(value,fallbackType);const p=f.payload||{};
  if(f.type==='work.awarded') return storyWorkAward(p);
  const line=storyRationLine(f.type,p);
  if(line) return line;
  const actor=actorLabel(f.actorId||f.subjects?.[0]||'')||'某人';
  const target=actorLabel(p.target_id||p.creditor_id||f.subjects?.[1]||'')||'另一名居民';
  if(f.type==='social.interacted') return lang==='zh'?`${actor}和${target}聊了一会儿，关系更近了一些`:`${actor} spent time with ${target}`;
  if(f.type==='social.rumor_shared') return lang==='zh'?`${actor}把“${p.rumor||'一条消息'}”告诉了${target}`:`${actor} shared a rumor with ${target}`;
  if(f.type==='social.helped') return lang==='zh'?`${actor}给了${target} ${p.quantity??1} 份${resourceLabel(p.resource||'food')}`:`${actor} helped ${target}`;
  if(f.type==='social.requested') return lang==='zh'?`${actor}向${target}请求 ${p.quantity??1} 份${resourceLabel(p.resource||'food')}`:`${actor} asked ${target} for ${p.resource||'a resource'}`;
  if(f.type==='social.request_resolved') return lang==='zh'?`${target}${p.outcome==='accepted'?'答应':'拒绝'}了${actor}的请求`:`${target} ${p.outcome==='accepted'?'accepted':'rejected'} ${actor}'s request`;
  if(f.type==='social.confronted') return lang==='zh'?`${actor}和${target}发生了一次正面争执`:`${actor} confronted ${target}`;
  if(f.type==='social.repaid') return lang==='zh'?`${actor}主动找到${target}，归还了 ${p.quantity??1} 份${resourceLabel(p.resource||'food')}`:`${actor} repaid ${target}`;
  if(f.type==='obligation.created') return lang==='zh'?`${actor}欠下了${target}一笔需要以后兑现的人情`:`${actor} now owes ${target}`;
  if(f.type==='obligation.fulfilled') return lang==='zh'?`${actor}兑现了对${target}的承诺`:`${actor} fulfilled an obligation to ${target}`;
  if(f.type==='obligation.defaulted') return lang==='zh'?`${actor}没有按期兑现对${target}的承诺，信任受到影响`:`${actor} defaulted on an obligation to ${target}`;
  return _storyBaseFactSentence(value,fallbackType);
};
const _storyBaseEventLabel=eventLabel;
eventLabel=function(type){
  if(type==='work.awarded') return lang==='zh'?'短工分配':'Shift allocation';
  if(STORY_RATIONS.has(type)) return STORY_RATIONS.get(type)[lang==='zh'?0:1];
  const labels={'social.interacted':'交往','social.rumor_shared':'交换消息','social.helped':'主动帮助','social.requested':'提出请求','social.request_resolved':'请求结果','social.confronted':'发生争执','social.repaid':'兑现人情','obligation.created':'形成承诺','obligation.fulfilled':'履约','obligation.defaulted':'失约'};
  if(lang==='zh'&&labels[type]) return labels[type];
  return _storyBaseEventLabel(type);
};
const _storyBaseEventSummary=eventSummary;
eventSummary=function(e){
  if(e.event_type==='work.awarded') return storyWorkAward(e.payload);
  const line=storyRationLine(e.event_type,e.payload||{});
  if(line) return line;
  const p=e.payload||{};const actor=actorLabel(e.actor_id||e.subject_ids?.[0]||'')||'';const target=actorLabel(p.target_id||p.creditor_id||e.subject_ids?.[1]||'')||'';
  if(e.event_type==='social.interacted') return `${actor} ↔ ${target}`;
  if(e.event_type==='social.rumor_shared') return `${actor} → ${target} · ${p.rumor||''}`;
  if(e.event_type==='social.helped') return `${actor} → ${target} · ${resourceLabel(p.resource||'food')} +${p.quantity??1}`;
  if(e.event_type==='social.requested') return `${actor} → ${target} · 请求${resourceLabel(p.resource||'food')}`;
  if(e.event_type==='social.request_resolved') return `${target} · ${p.outcome==='accepted'?'答应':'拒绝'}${actor}`;
  if(e.event_type==='social.confronted') return `${actor} ↔ ${target} · 争执`;
  if(e.event_type==='social.repaid') return `${actor} → ${target} · 归还${resourceLabel(p.resource||'food')} ${p.quantity??1}`;
  if(e.event_type==='obligation.created') return `${actor} → ${target} · 人情/债务`;
  if(e.event_type==='obligation.fulfilled') return `${actor} → ${target} · 已兑现`;
  if(e.event_type==='obligation.defaulted') return `${actor} → ${target} · 已失约`;
  return _storyBaseEventSummary(e);
};
const _storyBaseCompactMemories=uiCompactMemories;
uiCompactMemories=function(items){
  const all=uiMemories(items);
  const social=all.filter(m=>STORY_SOCIAL_FACTS.has(uiFactTypeOf(m.content,m.content?.fact_type))).slice(0,6);
  const rest=_storyBaseCompactMemories(items).filter(m=>!STORY_SOCIAL_FACTS.has(uiFactTypeOf(m.content,m.content?.fact_type)));
  return [...social,...rest].slice(0,10);
};
const _storyBaseObservationDigest=uiObservationDigest;
uiObservationDigest=function(items){
  const observations=uiObservations(items).slice().sort((a,b)=>(b.tick??0)-(a.tick??0));
  const social=observations.filter(o=>STORY_SOCIAL_FACTS.has(uiFactTypeOf(o.data,o.fact_type))).slice(0,6).map(o=>({label:uiFactType(uiFactTypeOf(o.data,o.fact_type)),tick:String(o.tick??''),text:uiFactSentence(o.data,o.fact_type)}));
  const base=_storyBaseObservationDigest(items);
  const keys=new Set(social.map(x=>`${x.label}|${x.tick}|${x.text}`));
  return [...social,...base.filter(x=>!keys.has(`${x.label}|${x.tick}|${x.text}`))].slice(0,10);
};
const _storyBaseNarrativeDigest=uiNarrativeDigest;
uiNarrativeDigest=function(events){
  // Work exclusively from the current narrator perspective. Ordinary technical
  // traffic can otherwise push a whole promise out of the 140-event digest.
  const decisions=[], shifts=[], rest=[];
  for(const e of events||[]){
    if(STORY_INTERNAL_FACTS.has(e.event_type)||storyPrivateEvent(e)) continue;
    if(e.event_type==='work.awarded') shifts.push(e);
    else if(STORY_RATIONS.has(e.event_type)||(e.event_type==='social.confronted'&&e.payload?.reason==='broken_promise')) decisions.push(e);
    else rest.push(e);
  }
  let work='';
  if(shifts.length){
    work=`<div class="section-title">${lang==='zh'?'短工分配':'Shift allocation'}</div>`;
    work+=shifts.slice(-5).map(e=>`<div class="narrative-event"><span class="tag">${lang==='zh'?'第 '+esc(e.tick)+' 回合':'Turn '+esc(e.tick)}</span> ${esc(storyWorkAward(e.payload))}</div>`).join('');
  }
  if(!decisions.length) return work+(rest.length||!work?_storyBaseNarrativeDigest(rest):'');
  const rows=decisions.slice(-9).map(e=>`<div class="narrative-event"><span class="tag">${lang==='zh'?'第 '+esc(e.tick)+' 回合':'Turn '+esc(e.tick)}</span><strong>${esc(eventLabel(e.event_type))}</strong> · ${esc(storyRationLine(e.event_type,e.payload||{}))}</div>`).join('');
  return work+`<div class="section-title">${lang==='zh'?'粮食之约':'Ration promises'}</div>${rows}`+(rest.length?_storyBaseNarrativeDigest(rest):'');
};
const _storyBaseRenderEvents=renderEvents;
renderEvents=function(events){
  const raw=events||[];
  // In a resident view the narrator already shows this person's local awards.
  // Do not keep awards from unrelated sites in the shared operator feed.
  _storyBaseRenderEvents(raw.filter(e=>!STORY_INTERNAL_FACTS.has(e.event_type)&&!storyPrivateEvent(e)
    &&(!selectedActor||![e.event_type,e.payload?.fact_type,e.payload?.content?.fact_type].includes('work.awarded'))));
  eventsData=raw;
  $('eventsRaw').textContent=$('eventsRaw').closest('details').hidden?'':fmt(raw);
};
"""


_GOAL_OLD = "html+=listSection(t('goals'),a.goals,g=>`<div class=\"item\"><div class=\"knowledge-meta\"><span class=\"tag\">${esc(uiStatusLabel(g.status))}</span><strong>${esc(uiGoalLabel(g.goal_type))}</strong></div><span class=\"hint\">${lang==='zh'?'优先级':'Priority'} ${valueOrDash(g.priority)}</span></div>`);"
_GOAL_NEW = "html+=storyLifeSection(a);html+=storyProfileSection(a);html+=storySocialStructureSection(a);html+=listSection(t('goals'),storyGoals(a.goals),g=>`<div class=\"item\"><div class=\"knowledge-meta\"><span class=\"tag\">${esc(uiStatusLabel(g.status))}</span><strong>${esc(uiGoalLabel(g.goal_type))}</strong>${g.parameters?.source_motivation?`<span class=\"tag\">${esc(storyMotivationLabel(g.parameters.source_motivation))}</span>`:''}</div><span class=\"hint\">${lang==='zh'?'优先级':'Priority'} ${valueOrDash(g.priority)}${g.parameters?.reason?` · ${esc(g.parameters.reason)}`:''}</span></div>`);"


def _story_html(html: str) -> str:
    if "WorldOS 世界观察台" not in html:
        return html
    html = html.replace("function renderActor(a){", _STORY_HELPERS + "\nfunction renderActor(a){", 1)
    html = html.replace('<div class="profile-title">${esc(name)}</div>',
                        '<div class="profile-title">${esc(name)}${storyRoleTag(identity.role)}</div>', 1)
    # Both async loaders write to the same panels. A previous request can
    # finish after a new selection (including a switch back to the same ID).
    html = html.replace("selectedActor=id;try", "const view=beginStoryView(id);try", 1)
    html = html.replace("selectedActor=null;try", "const view=beginStoryView(null);try", 1)
    html = html.replace(
        "renderActor(actor);renderNarrative(narrative);",
        "if(view!==storyViewVersion||actor.actor_id!==id||narrative.perspective_actor_id!==id)return;"
        "renderActor(actor);renderNarrative(narrative);",
        1,
    )
    html = html.replace("renderOverview(o);renderEvents(e);", "if(view!==storyViewVersion)return;renderOverview(o);renderEvents(e);", 1)
    html = html.replace(_GOAL_OLD, _GOAL_NEW, 1)
    return html


def make_console_handler(database_path: str | Path) -> type[BaseHTTPRequestHandler]:
    BaseHandler = make_extended_console_handler(database_path)
    base_send = BaseHandler._send

    class Handler(BaseHandler):
        def _send(
            self,
            status: HTTPStatus,
            payload: Any,
            content_type: str = "application/json; charset=utf-8",
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            if isinstance(payload, str) and content_type.startswith("text/html"):
                payload = _story_html(_summarize_html(_humanize_resident_html(payload)))
            base_send(self, status, payload, content_type, extra_headers=extra_headers)

    return Handler


def serve_world_console(
    database_path: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    if not 0 < port < 65536:
        raise ValueError("端口必须在 1 到 65535 之间")
    server = ThreadingHTTPServer((host, port), make_console_handler(database_path))
    try:
        server.serve_forever()
    finally:
        server.server_close()
