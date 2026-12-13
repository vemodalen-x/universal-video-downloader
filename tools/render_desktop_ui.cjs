// From the project root: pnpm --dir build/ui-dev add --ignore-scripts lucide-static@0.468.0 @resvg/resvg-js@2.6.2
// node tools/render_desktop_ui.cjs. These are build-only dependencies, never part of the app.
const fs = require('node:fs');
const path = require('node:path');
const modules = path.resolve(__dirname, '../build/ui-dev/node_modules');
const {Resvg} = require(path.join(modules, '@resvg/resvg-js'));
const lucide = path.join(modules, 'lucide-static');
const nodes = require(path.join(lucide, 'icon-nodes.json'));
const assets = path.resolve(__dirname, '../assets');
const names = [
  'layers', 'circle-arrow-down', 'clock-3', 'circle-alert', 'captions', 'circle-check', 'circle-minus',
  'scroll-text', 'folder-open', 'settings-2', 'plus', 'search', 'x', 'trash-2', 'play', 'pause',
  'square', 'rotate-cw', 'chevron-left', 'clipboard', 'link-2', 'globe', 'sliders-horizontal',
  'download', 'check', 'list-checks', 'folder', 'file-video', 'chevron-right', 'list-filter',
];
const colors = ['#555E6C','#086BD9','#FFFFFF','#9AA3B1','#DC4149','#198154','#AE650C'];
function icon(name, x, y, size, color) {
  const children = nodes[name].map(([tag, attrs]) =>
    '<' + tag + ' ' + Object.entries(attrs).map(([k,v]) => k+'="'+v+'"').join(' ') + '/>').join('');
  return '<g transform="translate('+x+' '+y+') scale('+(size/24)+')" fill="none" stroke="'+color+'" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'+children+'</g>';
}
function box(x, y, size, fill, border, radius=8) {
  return '<rect x="'+(x+0.5)+'" y="'+(y+0.5)+'" width="'+(size-1)+'" height="'+(size-1)+'" rx="'+radius+'" fill="'+fill+'" stroke="'+(border||fill)+'"/>';
}
let svg = '<svg xmlns="http://www.w3.org/2000/svg" width="'+names.length*24+'" height="288">';
colors.forEach((color, j) => names.forEach((name, i) => {svg += icon(name,i*24+3,j*24+3,18,color);}));
const fills = [
  ['#0877EF'], ['#0068DC'], ['#005CC2'], ['#B2D3F8'], ['#F1F3F6'], ['#E7EBF0'], ['#DCE2E9'],
  ['#F7F8FA'], ['#FFFFFF','#DDE1E7'], ['#FFFFFF','#2684FF'], ['#DFECFF'], ['#F1F6FE'],
  ['#FFECEE'], ['#FFDCDE'], ['#EBEEF2'], ['#F5F6F8'], ['#FFFFFF'],
];
fills.forEach(([fill,border],i) => {svg += box(24*i,168,24,fill,border);});
const tiles = [
  ['film','#E7F1FF','#2578E5'], ['video','#F0EAFE','#795BCB'], ['cloud','#E1F7F2','#128571'],
  ['file-video','#E9EFF7','#57708E'], ['youtube','#FFEBED','#EA414B'],
];
tiles.forEach(([name,bg,fg],i) => {svg += box(i*48,192,44,bg,null,10)+icon(name,i*48+10,202,24,fg);});
svg += box(240,192,80,'#E9F3FF',null,20)+icon('download',260,212,40,'#1478ED');
svg += box(324,192,80,'#F1F3F6',null,20)+icon('search',344,212,40,'#778292');
['#FFFFFF','#0877EF','#F2F4F7','#ABC8EA'].forEach((fill,i) => {
  const x = 424 + i*24;
  svg += box(x+3,195,18,fill,i%2 ? fill : '#BFC6D0',5);
  if (i%2) svg += icon('check',x+4,196,16,'#FFFFFF');
});
svg += '</svg>';
fs.writeFileSync(path.join(assets,'desktop_ui.png'), new Resvg(svg).render().asPng());
fs.copyFileSync(path.join(lucide,'LICENSE'), path.join(assets,'LUCIDE-LICENSE.txt'));
