const config={appId:'com.mrblack.aviario',appName:'Aviario Mr. Black',webDir:'www',server:{url:process.env.AVIARIO_MOBILE_URL||'http://localhost:5000/login',cleartext:process.env.AVIARIO_MOBILE_CLEAR_TEXT==='1'}};
module.exports=config;
