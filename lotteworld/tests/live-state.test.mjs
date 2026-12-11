import assert from 'node:assert/strict';
import {VisitorTimeline} from '../web/live-state.mjs';

const clock = time => ({sim_time_s: time, time_scale: 6});
const visitor = (point, walk_trail) => ({visitor_id: 1, state: 'walking_to_queue', point, walk_trail});
const timeline = new VisitorTimeline();
timeline.push([visitor([0, 0])], clock(0), 0);
timeline.push([visitor([1, 1.4], [[0, 0, 0], [1, 1, 0], [2.4, 1, 1.4]])], clock(2.4), 400);
for (const [now, expected] of [[600, [.6, 0]], [700, [1, .2]], [950, [1, 1.4]]]) {
  const {people: [person]} = timeline.sample(now);
  assert.ok(Math.abs(person.x - expected[0]) < 1e-8);
  assert.ok(Math.abs(person.z - expected[1]) < 1e-8);
}
assert.equal(timeline.sample(950).pending, false);
timeline.push([visitor([20, 20])], clock(30), 5000);
assert.equal(timeline.sample(5000).people[0].x, 20);
timeline.clear();
assert.deepEqual(timeline.sample(5100).people, []);
timeline.push([{...visitor([50, 50]), aboard: true}], clock(0), 0);
timeline.push([visitor([2, 1], [[1.6, 2, 0], [2.4, 2, 1]])], clock(2.4), 400);
const onRide = timeline.sample(650).people[0];
assert.deepEqual([onRide.x, onRide.z, onRide.aboard], [50, 50, true]);
const unloading = timeline.sample(800).people[0];
assert.equal(unloading.x, 2);
assert.ok(Math.abs(unloading.z - .25) < 1e-8);
assert.equal(unloading.aboard, false);
console.log('보행 경유점 보간, 차량 표식과 하차 위치 전환, 갱신 지연 뒤 복구 검사 통과');

timeline.clear();
timeline.push([{...visitor([0, 0]), state: 'approaching_queue_gate'}], clock(0), 0);
timeline.push([{
  ...visitor([2, 0], [[0, 0, 0], [1.2, 1, 0], [2.4, 2, 0]]),
  state: 'joining_queue', queue_entry_at_sim_s: 1.2,
}], clock(2.4), 400);
assert.equal(timeline.sample(699).people[0].state, 'approaching_queue_gate');
const [atGate] = timeline.sample(700).people;
assert.equal(atGate.state, 'joining_queue');
assert.deepEqual([atGate.x, atGate.z], [1, 0]);

timeline.clear();
timeline.push([{...visitor([0, 0]), state: 'walking_to_board'}], clock(0), 0);
timeline.push([{...visitor([1.4, 0], [[0, 0, 0], [1, 1.4, 0]]), state: 'at_boarding_point'}], clock(2.4), 400);
const [approaching] = timeline.sample(600).people;
assert.ok(Math.abs(approaching.x - .84) < 1e-8);
assert.deepEqual(timeline.sample(700).people, [], '출발 전이어도 탑승 위치에 도착한 사람은 보행 모형에서 숨긴다.');
assert.deepEqual(timeline.sample(950).people, []);
timeline.push([{...visitor(null), state: 'on_ride'}], clock(4.8), 800);
assert.deepEqual(timeline.sample(1300).people, []);
timeline.push([{...visitor([2, 0]), state: 'walking_from_ride'}], clock(7.2), 1200);
assert.equal(timeline.sample(1800).people[0].state, 'walking_from_ride');
console.log('탑승 접근 보간, 출발 전 모형 숨김과 하차 모형 복귀 검사 통과');

timeline.clear();
const exiting = {...visitor([0, 0]), state: 'walking_to_exit', exit_path: [[0, 0], [3, 0]], exit_at_sim_s: 1.5};
timeline.push([exiting], clock(0), 0);
timeline.push([], clock(2.4), 400);
assert.deepEqual(timeline.sample(625).people.map(({x,z}) => [x,z]), [[1.5, 0]]);
assert.equal(timeline.sample(749).people.length, 1);
assert.deepEqual(timeline.sample(750).people, [], '서버 퇴장 시각에 표시를 끝낸다.');
assert.deepEqual(timeline.sample(20000).people, [], '퇴장한 모형을 화면에 따로 남기지 않는다.');
console.log('서버가 정한 퇴장 경계까지 보간하고 지정 시각에 모형을 제거한다.');

timeline.clear();
timeline.push([visitor([0, 0])], clock(0), 0);
timeline.push([{...visitor([1, 0], [[0, 0, 0], [2.4, 1, 0]]), hidden_at: 2.4}], clock(4.8), 800);
assert.equal(timeline.sample(0, 1.2).people[0].x, .5);
assert.deepEqual(timeline.sample(0, 2.4).people, []);
const qrTimeline = new VisitorTimeline();
qrTimeline.push([visitor([3, 0])], clock(2.4), 470);
qrTimeline.push([visitor([5.4, 0])], clock(4.8), 820);
assert.deepEqual(qrTimeline.sample(820, 1.2).people, []);
assert.equal(qrTimeline.sample(820, 3.6).people[0].x, 4.2);

const buffered = new VisitorTimeline({bufferMs: 1500});
buffered.push([visitor([0, 0])], clock(0), 0);
buffered.push([visitor([4.8, 0])], clock(4.8), 850);
buffered.push([visitor([12, 0])], clock(12), 2100);
assert.equal(buffered.sample(2350).people[0].x, 5.1);
assert.equal(buffered.sample(3500).people[0].x, 12);
assert.equal(buffered.sample(3600).pending, false);
buffered.push([visitor([50, 0])], clock(50), 10000);
assert.equal(buffered.sample(10000).people[0].x, 50);
console.log('QR 지도는 응답 간격 변화에도 확인한 좌표를 보간하고 긴 연결 중단 뒤 복구한다.');

const adaptive = new VisitorTimeline({bufferMs: 1500, adaptivePlayback: true});
adaptive.push([visitor([0, 0])], clock(0), 0);
adaptive.push([visitor([8.4, 0])], clock(8.4), 1400);
let lastTime = 0;
for (let now = 1500; now <= 3100; now += 20) {
  const {time, pending} = adaptive.sample(now);
  assert.ok(time >= lastTime && time < 8.4 && pending);
  lastTime = time;
}
adaptive.push([visitor([12, 0])], clock(12), 3110);
assert.ok(adaptive.sample(3120).time > lastTime);
assert.equal(adaptive.sample(10000).people[0].x, 12);
console.log('수신이 늦어지면 보행 속도를 완만히 줄이고 마지막으로 받은 좌표에서 멈춘다.');

// 배포 환경에서 관측한 400ms 주기 누락과 불규칙한 수신 간격을 재현한다.
const playback = {bufferMs: 1000, adaptivePlayback: true};
const crowd = new VisitorTimeline(playback);
const participant = new VisitorTimeline(playback);
const arrivals = [[0, 0], [404, 2.4], [772, 4.8], [1308, 7.2], [2110, 12],
  [2984, 16.8], [3742, 21.6], [4546, 26.4], [5289, 31.2]];
let previousTime = 0;
for (let now = 0; now <= 5600; now += 20) {
  if (arrivals.length && arrivals[0][0] <= now) {
    const [received, time] = arrivals.shift();
    crowd.push([visitor([time, 0])], clock(time), received);
    participant.push([visitor([time, 1])], clock(time), received);
  }
  const {time, people: [walker]} = crowd.sample(now);
  const {people: [character]} = participant.sample(now, time);
  assert.equal(character.x, walker.x);
  if (now <= 1000) assert.equal(time, 0);
  else assert.ok(time > previousTime && time - previousTime <= .02 * 6 * 1.08 + 1e-8);
  previousTime = time;
}
console.log('PC 지도는 갱신 주기를 건너뛰어도 배경 방문객과 QR 참여자를 같은 시각에 끊김 없이 표시한다.');
