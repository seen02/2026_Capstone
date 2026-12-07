import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {bridgeOuterEnd} from '../web/navigation.mjs';
import {queueLayout} from '../web/queue.mjs';

const map=JSON.parse(readFileSync(new URL('../configs/map.json',import.meta.url),'utf8'));
const nodes=Object.fromEntries(map.geometry.nodes.map(n=>[n.id,n.point]));
const {layout_scale: scale=1}=map.geometry.queue_rules;
for(const facility of map.facilities) {
  const queue=queueLayout(facility.queue,nodes[facility.entrance],map.geometry.queue_rules,
    facility.boarding_capacity,facility.bounds,facility.queue_capacity);
  const [x,z,w,d]=facility.queue;
  assert.deepEqual(queue.points[0],nodes[facility.entrance]);
  assert.ok(queue.capacity>=Math.ceil(facility.boarding_capacity*2.5));
  assert.equal(queue.capacity,queue.slots.length);
  assert.equal(queue.capacity,facility.queue_capacity);
  assert.deepEqual(queue.slot_indices.map(i=>queue.points[i]),queue.slots);
  assert.ok(queue.withdrawal_slot_indices.every((i,j)=>{
    const gap=Math.hypot(...queue.withdrawal[i].map((value,k)=>value-queue.slots[j][k]));
    return gap>=.64*scale-1e-6 && gap<=.65*scale;
  }));
  assert.ok(queue.slot_indices.some(i=>{
    const [[ax,az],[bx,bz],[cx,cz]]=queue.points.slice(i-1,i+2);
    return Math.abs((bx-ax)*(cz-bz)-(bz-az)*(cx-bx))>1e-6;
  }),facility.id+' 반원 회전부에 대기 자리가 있어야 합니다.');
  const rideDistance=([a,b])=>Math.hypot(Math.max(facility.bounds[0]-a,0,a-facility.bounds[0]-facility.bounds[2]),Math.max(facility.bounds[1]-b,0,b-facility.bounds[1]-facility.bounds[3]));
  assert.ok(rideDistance(queue.boarding_exit)<rideDistance(nodes[facility.entrance]),facility.id+' 탑승 진입이 시설에 더 가까워야 합니다.');
  assert.deepEqual(queue.points.at(-1),queue.boarding_exit);
  assert.equal(rideDistance(queue.boarding_target),0);
  assert.equal(queue.railPaths.length,3);
  assert.ok(queue.railPaths[1].length>=2 && queue.railPaths[1].length<=4);
  for(const path of [queue.railPaths[0],queue.railPaths[2]]) {
    assert.ok(path.length>50);
    assert.ok(path.every(p=>p.every(Number.isFinite)));
    // 반원 회전부가 세분된 연속 경계이며 서로 떨어진 직선 칸막이가 아니다.
    assert.ok(path.slice(1).filter((p,i)=>Math.hypot(p[0]-path[i][0],p[1]-path[i][1])<.64*scale).length>40);
  }
  const edgeTolerance=1e-8;
  for(const [px,pz] of [...queue.points,...queue.rails.flat(),...queue.withdrawal]) {
    assert.ok(px>=x-edgeTolerance&&px<=x+w+edgeTolerance&&pz>=z-edgeTolerance&&pz<=z+d+edgeTolerance);
  }
}

const exitBridge = map.geometry.edges.find(edge => edge.kind === 'bridge');
const bridgeEntrance = nodes[exitBridge.source === map.geometry.boundary ? exitBridge.target : exitBridge.source];
const bridgeExit = bridgeOuterEnd(bridgeEntrance, nodes[map.geometry.boundary], exitBridge.outer_walk_m ?? 0);
const boundary = nodes[map.geometry.boundary];
const extension = boundary.map((value, index) => bridgeExit[index] - value);
assert.ok(Math.abs(Math.hypot(...extension) - exitBridge.outer_walk_m) < 1e-9);
assert.ok(extension.every((value, index) => value * (boundary[index] - bridgeEntrance[index]) >= 0));
console.log('6개 접힌 대기줄과 다리 바깥쪽 연장 검사 통과');
