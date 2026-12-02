// Transmet le son du micro à la page, par petits blocs.
class IrisCapture extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) this.port.postMessage(channel.slice(0));
    return true;
  }
}
registerProcessor('iris-capture', IrisCapture);
