import {build} from 'vite';

await build({
  configLoader: 'runner',
  plugins: [{
    name: 'record-a2ui-messages',
    enforce: 'pre',
    transform(code, id) {
      if (!id.endsWith('/teacher-chat/TeacherVisual.jsx')) return;
      return `${code}
        const processOriginal = MessageProcessor.prototype.processMessages;
        MessageProcessor.prototype.processMessages = function (messages, ...args) {
          window.dispatchEvent(new CustomEvent('acceptance-a2ui', {detail: structuredClone(messages)}));
          return processOriginal.call(this, messages, ...args);
        };
      `;
    },
  }],
});
