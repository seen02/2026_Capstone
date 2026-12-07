export function rewardImage(reward, lazy = true) {
  const image = document.createElement('img');
  image.src = reward.image;
  image.alt = '';
  image.width = 512;
  image.height = 512;
  image.loading = lazy ? 'lazy' : 'eager';
  image.decoding = 'async';
  return image;
}

export function label(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}
