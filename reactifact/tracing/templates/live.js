/* Shared live-update helper: EventSource SSE with polling fallback. */
(function(){
  function connect(opts){
    opts=opts||{};
    const pollMs=opts.pollMs||3000;
    let es=null,poll=null,closed=false,status='offline';
    function setStatus(next){if(status===next)return;status=next;if(opts.onStatus)opts.onStatus(next);}
    function startPolling(){
      if(poll!==null||closed)return;
      poll=setInterval(function(){if(!document.hidden&&opts.onChange)opts.onChange({kind:'poll'});},pollMs);
      setStatus('polling');
    }
    function stopPolling(){if(poll!==null){clearInterval(poll);poll=null;}}
    function open(){
      if(closed)return;
      if(!window.EventSource){startPolling();return;}
      try{es=new EventSource(opts.url);}catch(_){startPolling();return;}
      es.onopen=function(){stopPolling();setStatus('live');};
      es.onmessage=function(event){
        let data={};
        try{data=JSON.parse(event.data||'{}');}catch(_){data={kind:'poll'};}
        if(opts.onChange)opts.onChange(data);
      };
      es.onerror=function(){
        if(closed)return;
        try{es.close();}catch(_){}
        es=null;
        startPolling();
      };
    }
    open();
    return {
      close:function(){closed=true;if(es){try{es.close();}catch(_){}}es=null;stopPolling();setStatus('closed');},
      status:function(){return status;},
      reconnect:function(){if(es){try{es.close();}catch(_){}}es=null;stopPolling();closed=false;open();}
    };
  }
  window.ReactifactLive={connect:connect};
})();
