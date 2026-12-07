function copyText(t,btn){navigator.clipboard.writeText(t).then(()=>{if(btn){let o=btn.textContent;btn.textContent='Copied!';setTimeout(()=>btn.textContent=o,1200)}})}
function toggleTheme(){fetch('/settings/theme',{method:'POST'}).then(()=>location.reload())}
