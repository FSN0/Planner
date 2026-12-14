/* Recuadro para firmar con el dedo o el ratón. Sin dependencias.
 *   var pad = FirmaPad(document.getElementById('lienzo'));
 *   pad.vacio(); pad.borrar(); pad.png();  // data:image/png;base64,...
 */
(function (global) {
  'use strict';
  function FirmaPad(canvas, opciones) {
    opciones = opciones || {};
    var ctx = canvas.getContext('2d');
    var trazos = 0;
    var dibujando = false;
    var ultimo = null;
    var grosor = opciones.grosor || 2.4;

    function ajustar() {
      var ratio = Math.max(window.devicePixelRatio || 1, 1);
      var rect = canvas.getBoundingClientRect();
      var copia = trazos ? canvas.toDataURL('image/png') : null;
      canvas.width = Math.round(rect.width * ratio);
      canvas.height = Math.round(rect.height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.strokeStyle = opciones.color || '#0b1f4d';
      ctx.lineWidth = grosor;
      if (copia) {
        var img = new Image();
        img.onload = function () { ctx.drawImage(img, 0, 0, rect.width, rect.height); };
        img.src = copia;
      }
    }

    function punto(ev) {
      var rect = canvas.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    }

    canvas.style.touchAction = 'none';
    canvas.addEventListener('pointerdown', function (ev) {
      ev.preventDefault();
      dibujando = true;
      ultimo = punto(ev);
      try { canvas.setPointerCapture(ev.pointerId); } catch (e) {}
      ctx.beginPath();
      ctx.arc(ultimo.x, ultimo.y, grosor / 2, 0, Math.PI * 2);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fill();
    });
    canvas.addEventListener('pointermove', function (ev) {
      if (!dibujando) return;
      ev.preventDefault();
      var p = punto(ev);
      ctx.beginPath();
      ctx.moveTo(ultimo.x, ultimo.y);
      ctx.lineTo(p.x, p.y);
      ctx.stroke();
      ultimo = p;
    });
    function fin(ev) {
      if (!dibujando) return;
      dibujando = false;
      trazos += 1;
      if (opciones.alCambiar) opciones.alCambiar();
      try { canvas.releasePointerCapture(ev.pointerId); } catch (e) {}
    }
    canvas.addEventListener('pointerup', fin);
    canvas.addEventListener('pointercancel', fin);
    canvas.addEventListener('pointerleave', fin);
    window.addEventListener('resize', ajustar);
    ajustar();

    return {
      vacio: function () { return trazos === 0; },
      borrar: function () {
        trazos = 0;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        if (opciones.alCambiar) opciones.alCambiar();
      },
      png: function () { return canvas.toDataURL('image/png'); },
      ajustar: ajustar
    };
  }
  global.FirmaPad = FirmaPad;
})(window);
