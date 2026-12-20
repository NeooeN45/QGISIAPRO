function makeGlobe(){
 const c=document.querySelector('#globe'),g=c.getContext('2d');
 g.setTransform(2,0,0,2,220,220);
 function halo(x,y,r,colors){
  const grad=g.createRadialGradient(x,y,0,x,y,r);colors.forEach((s,i)=>grad.addColorStop(i/(colors.length-1),s));g.fillStyle=grad;g.fillRect(-110,-110,220,220)
 }
 halo(0,0,109,['#637dffab','#6363ff65','#788aff00']);
 g.save();g.beginPath();g.arc(0,0,78,0,Math.PI*2);g.clip();
 let grad=g.createLinearGradient(-55,-72,64,76);
 ['#e1fcff','#4ccfff','#4059e3','#29268b','#935df5','#dbbbff'].forEach((col,i)=>grad.addColorStop(i/5,col));
 g.fillStyle=grad;g.fillRect(-80,-80,160,160);
 halo(-12,10,78,['#100e4eea','#1d255cb0','#070d5500']);
 halo(30,-29,58,['#8d51fb99','#6352d577','#393c8300']);
 g.rotate(-.27);g.globalCompositeOperation='screen';
 for(let i=0;i<105;i++){
  let t=(i/104)*2-1;
  let w=Math.sqrt(1-t*t);
  g.lineWidth=i%5===0?1.32:.76;
  g.beginPath();
  for(let j=0;j<=180;j++){
   let x=j/90-1;let u=(x*78);let h=Math.sqrt(1-x*x);
   let y=78*t*h+29*Math.sin(x*3.6+1.6*t+.6)*h*w*w-10*Math.sin(x*5.2-t*3+1.3)*h*w*w;
   g.lineTo(u,y)
  }
  g.strokeStyle='rgba(158,208,255,'+(.3+.23*Math.cos(8*t+.7))+')';g.stroke()
 }
 halo(-48,-35,63,['#a1f2ffc2','#5aefff33','#5aefff00']);
 halo(41,49,60,['#ff98ffd6','#e378ff48','#c16aff00']);
 let rim=g.createRadialGradient(0,0,58,0,0,78);
 rim.addColorStop(0,'#9bdeff00');rim.addColorStop(.79,'#bef5ff22');rim.addColorStop(1,'#e2feffaf');
 g.fillStyle=rim;g.fillRect(-110,-110,220,220);
 g.restore();
}
function terrain(){
 const c=document.querySelector('#relief'),g=c.getContext('2d');const w=c.clientWidth,h=c.clientHeight;if(!w||!h)return;
 const scale=Math.min(2,window.devicePixelRatio||1);c.width=w*scale;c.height=h*scale;g.setTransform(scale,0,0,scale,0,0);
 const m=Math.sin, f=Math.cos, e=(x)=>Math.exp(-x*x);
 for(let i=0;i<94;i++){
  const t=i/93;g.beginPath();
  for(let x=0;x<w+4;x+=2){
    let u=x/w;
    let y=.52+.67*t-.28*e((u-.04-t*.12)/.125)-.33*e((u-.96+t*.22)/.14)+.13*e((u-.54)/.25)+.052*m(19*u+7*t+.3)+.038*m(34*u-6*t+1)+.018*f(62*u+6*t)+.014*m(81*u-5*t);
    y+=.035*m(29*u+t*4)*(1-t)+.014*m(77*u+5*t)*f(5*t);
    g.lineTo(x,h*y)
  }
  g.lineTo(w+5,h+2);g.lineTo(-1,h+2);g.closePath();g.fillStyle=i?'rgba(4,8,23,.046)':'rgba(4,8,23,.27)';g.fill();
  const grad=g.createLinearGradient(0,0,w,0);
  let a=(.32-.28*t)*(.87+.13*m(9*t));grad.addColorStop(0,'rgba(76,174,255,'+a+')');grad.addColorStop(.48,'rgba(139,147,255,'+a*.55+')');grad.addColorStop(1,'rgba(184,123,255,'+a+')');
  g.strokeStyle=grad;g.lineWidth=.84;g.stroke()
 }
}
makeGlobe();terrain();let paintId;
new ResizeObserver(()=>{cancelAnimationFrame(paintId);paintId=requestAnimationFrame(terrain)}).observe(document.querySelector('#relief'));
