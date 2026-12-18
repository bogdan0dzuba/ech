const courses=[{title:"Курс акварели",price:"4 900 ₽"},{title:"Скетчинг с нуля",price:"3 900 ₽"}];
const about="Школа работает с 2018 года, выпускников более 3 000.";
document.getElementById("app").innerHTML=courses.map(c=>`<h2>${c.title}</h2><p>${c.price}</p>`).join("")+`<p>${about}</p>`;
