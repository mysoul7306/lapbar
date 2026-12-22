export const meta = {
  name: 'review-lane',
  description: '검수 레인: 읽기 전용 렌즈 N개가 지적 → 지적별 독립 반증 (high 2, medium 1) → 부모가 재채점 뒤 수정. args = { target, context, lenses:[{key,prompt}], verifierBudget?, signedOverBudget? }',
  phases: [
    { title: 'Review', detail: '렌즈별 읽기 전용 지적 (심각도순, 상한 있음)' },
    { title: 'Verify', detail: '지적별 반증 - 기본 태도 = 틀렸다고 가정하고 근거 찾기' },
  ],
}
// 입력 (args): target = 무엇을 검수하나 (한 문장), context = 경로, 이미 기계로 확인한 것, 출력 규칙 (문자열),
//              lenses = [{key, prompt}] (≤ 3), verifierBudget (기본 7, 합계 agent ≤ 10 - rules/subagent-review.md)
const A = args || {}
const LENSES = (A.lenses || []).slice(0, 3)
if (!LENSES.length) throw new Error('args.lenses 가 비었어 - 렌즈 1~3개 (key, prompt) 를 넘겨 줘')
const sameKeys = LENSES.map(l => String(l.key)).filter((key, i, keys) => keys.indexOf(key) !== i)
if (sameKeys.length) throw new Error(`args.lenses 의 key 가 겹쳤어: ${sameKeys.join(', ')} - 지적 id 가 key 로 만들어져서 렌즈마다 달라야 해`)
let VERIFIER_BUDGET = Math.max(0, Number.isInteger(A.verifierBudget) ? A.verifierBudget : 7)  // 음수면 아래 slice(0, -1) 이 끝에서부터 세어 거의 전부 돈다
if (LENSES.length + VERIFIER_BUDGET > 10 && !A.signedOverBudget) {
  log(`agent 합계 ${LENSES.length + VERIFIER_BUDGET} > 10 - 사용자 사인 (args.signedOverBudget) 이 없어 반증 예산을 ${10 - LENSES.length} 로 줄임 (rules/subagent-review.md)`)
  VERIFIER_BUDGET = 10 - LENSES.length
}
// 사용자 승인 원문 + [그 뒤 메시지는 취소가 아니다] - 서브에이전트는 마지막 사용자 메시지를 과제로 본다
const APPROVAL = `${A.target || ''}\n(이 작업은 사용자가 승인한 것이고, 그 뒤에 온 메시지는 이 작업의 취소가 아니다)`

const FINDINGS_SCHEMA = { type: 'object', properties: {
  findings: { type: 'array', items: { type: 'object', properties: {
    severity: { type: 'string', enum: ['high', 'medium', 'low'] }, file: { type: 'string' }, line: { type: 'integer' },
    claim: { type: 'string' }, evidence: { type: 'string' }, fix: { type: 'string' } },
    required: ['severity', 'file', 'claim', 'evidence', 'fix'] } },
  coverage_note: { type: 'string' } }, required: ['findings', 'coverage_note'] }
const VERDICT_SCHEMA = { type: 'object', properties: {
  verdicts: { type: 'array', items: { type: 'object', properties: {
    id: { type: 'string' }, verdict: { type: 'string', enum: ['confirmed', 'refuted', 'uncertain'] },
    reason: { type: 'string' }, corrected_severity: { type: 'string', enum: ['high', 'medium', 'low'] } },
    required: ['id', 'verdict', 'reason'] } } }, required: ['verdicts'] }

const COMMON = `${A.context || ''}
출력 규칙: 심각도순으로 최대 8건. 각 지적은 파일 경로와 줄 번호, 인용 가능한 근거 (원문 한 구절), 고치는 방법 한 줄. 확신 없는 건 low. 지적할 게 없는 영역은 coverage_note 에 [확인했고 문제 없음] 으로 (무엇을 어디까지 읽었는지). 추측으로 지적하지 말고 실제로 대조한 것만. 실측이 필요하면 [실측 요청] (명령, 전제, 부수효과, 판정 기준) 으로 적어 줘 - 실행은 부모가 한다.`

phase('Review')
const reviews = await parallel(LENSES.map(l => () =>
  agent(`${APPROVAL}\n${COMMON}\n렌즈 = [${l.key}] ${l.prompt}`,
    { label: `lens:${l.key}`, phase: 'Review', schema: FINDINGS_SCHEMA, model: 'opus', effort: 'high', agentType: 'review-readonly' })))

const all = []
reviews.forEach((r, i) => {
  if (!r) { log(`렌즈 ${LENSES[i].key} 결과 없음`); return }
  r.findings.forEach((f, j) => all.push({ ...f, id: `${LENSES[i].key}-${j + 1}`, lens: LENSES[i].key }))
})
const coverage = reviews.map((r, i) => ({ lens: LENSES[i].key, note: r ? r.coverage_note : null }))
// 렌즈 간 중복 병합: 다른 렌즈 + 같은 파일 + 줄 ±3 → 하나로. 반증 자리를 아끼고 high 반증자 2명이 한 이슈만 보는 일을 막는다
// 같은 렌즈의 지적끼리는 합치지 않는다 (한 렌즈가 둘로 적은 것은 서로 다른 지적이다)
// id, line (±3 의 기준점), dup_of 는 먼저 온 지적의 것. 본문 (severity, claim, evidence, fix) 은 severity 가 가장 높은 쪽이 앞에 오고 나머지는 [병합된 지적 id] 를 달고 뒤에 붙는다
// lead_id = 맨 앞 본문의 주인 id (id 와 다를 수 있다). 반증 prompt 에서는 맨 앞 본문에도 표지를 달아 어느 주장이 어느 id 인지 보이게 한다
const RANK = { high: 3, medium: 2, low: 1 }
const groups = []
for (const f of all) {
  const hit = groups.find(g => g[0].file === f.file && f.line != null && g[0].line != null && Math.abs(g[0].line - f.line) <= 3 && !g.some(p => p.lens === f.lens))
  if (hit) hit.push(f)
  else groups.push([f])
}
const mergeMark = id => `[병합된 지적 ${id}] `
const mergeGroup = g => {
  const ranked = [...g].sort((a, b) => RANK[b.severity] - RANK[a.severity])
  const text = field => ranked.map((p, i) => i ? `${mergeMark(p.id)}${p[field]}` : p[field]).join('\n')
  return { ...g[0], severity: ranked[0].severity, claim: text('claim'), evidence: text('evidence'), fix: text('fix'), lead_id: ranked[0].id, dup_of: g.slice(1).map(p => p.id) }
}
const merged = groups.map(mergeGroup)
if (merged.length < all.length) log(`렌즈 간 중복 병합 ${all.length} → ${merged.length}`)
all.length = 0; merged.forEach(m => all.push(m))
log(`지적 ${all.length} (high ${all.filter(f => f.severity === 'high').length}, medium ${all.filter(f => f.severity === 'medium').length}, low ${all.filter(f => f.severity === 'low').length})`)

phase('Verify')
const chunk = (arr, n) => { const o = []; for (let i = 0; i < arr.length; i += n) o.push(arr.slice(i, i + n)); return o }
const jobs = []
chunk(all.filter(f => f.severity === 'high'), 4).forEach((c, i) => { jobs.push({ tag: `high-a-${i + 1}`, items: c }); jobs.push({ tag: `high-b-${i + 1}`, items: c }) })
chunk(all.filter(f => f.severity === 'medium'), 4).forEach((c, i) => jobs.push({ tag: `medium-${i + 1}`, items: c }))
let used = jobs.slice(0, VERIFIER_BUDGET)
while (used.length && used[used.length - 1].tag.startsWith('high-a-') && !used.some(j => j.tag === used[used.length - 1].tag.replace('high-a-', 'high-b-'))) used = used.slice(0, -1)  // high 는 쌍으로만
const skipped = jobs.slice(used.length).filter(j => !j.tag.startsWith('high-b-'))  // high 의 a, b 는 같은 묶음이라 한 번만 센다
if (skipped.length) log(`검증자 예산 ${VERIFIER_BUDGET} 초과 - ${skipped.length} 묶음 (지적 ${skipped.flatMap(j => j.items).length}) 은 부모가 직접 판정`)

const describeFinding = f => {
  const lead = f.dup_of.length ? mergeMark(f.lead_id) : ''
  return `- id ${f.id} [${f.severity}] ${f.file}${f.line ? ':' + f.line : ''}\n  주장: ${lead}${f.claim}\n  근거: ${lead}${f.evidence}\n  제안: ${lead}${f.fix}`
}
const verifyPrompt = job => `${APPROVAL}\n반증 레인이야~ 아래 지적들을 파일을 직접 열어 반박해 줘 (읽기 전용). 기본 태도 = 지적이 틀렸다고 가정하고 근거를 찾는다. 인용 구절이 실제로 그 줄에 있는지, [없다] 고 한 내용이 정말 다른 파일 (archive 포함) 에도 없는지 Grep 으로 확인. 맞으면 confirmed, 틀렸거나 이미 다른 곳에 해결돼 있으면 refuted (이유에 파일 경로와 줄), 판정 불가면 uncertain. severity 가 과하거나 부족하면 corrected_severity 로. 본문에 [병합된 지적] 표지가 있으면 여러 렌즈의 지적을 합친 것이니 표지에 적힌 id 마다 판정을 하나씩.
${A.context || ''}
지적 목록:
${job.items.map(describeFinding).join('\n')}`

const verdicts = await parallel(used.map(job => () =>
  agent(verifyPrompt(job), { label: `verify:${job.tag}`, phase: 'Verify', schema: VERDICT_SCHEMA, model: 'opus', effort: 'xhigh', agentType: 'review-readonly' })))

const byId = {}
verdicts.forEach((v, i) => { if (!v) { log(`검증 ${used[i].tag} 결과 없음`); return }
  v.verdicts.forEach(x => { (byId[x.id] = byId[x.id] || []).push({ ...x, by: used[i].tag }) }) })
// 병합된 지적의 판정은 합쳐진 id 전부에서 모은다 - 어느 주장에 대한 것인지는 판정의 id 가 말한다
const judged = all.map(f => ({ ...f, verdicts: [f.id, ...f.dup_of].flatMap(id => byId[id] || []) }))
const known = judged.flatMap(f => [f.id, ...f.dup_of])
const strayIds = Object.keys(byId).filter(id => !known.includes(id))
if (strayIds.length) log(`지적 목록에 없는 id 로 온 판정은 버림: ${strayIds.join(', ')}`)
// unverified_ids = 검증 판정이 하나도 없는 high, medium (예산 초과, 검증 agent 가 죽음, 답에서 빠짐)
return { coverage, findings: judged,
  unverified_ids: judged.filter(f => f.severity !== 'low' && !f.verdicts.length).map(f => f.id),
  low_ids: judged.filter(f => f.severity === 'low').map(f => f.id) }
