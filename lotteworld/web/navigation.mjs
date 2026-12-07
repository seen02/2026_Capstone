/** 서버 지도 설정의 다리 바깥쪽 연장 끝을 3D 표시 좌표로 계산한다. */
export function bridgeOuterEnd(landing, boundary, extension) {
  const length = Math.hypot(boundary[0] - landing[0], boundary[1] - landing[1]);
  return boundary.map((end, index) => end + (end - landing[index]) * extension / length);
}
