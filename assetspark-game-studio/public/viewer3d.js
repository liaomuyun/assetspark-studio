import * as THREE from './vendor/three/three.module.min.js';
import {OrbitControls} from './vendor/three/OrbitControls.js';
import {GLTFLoader} from './vendor/three/GLTFLoader.js';

export function createViewer(host, onPose) {
  const scene = new THREE.Scene();
  const renderer = new THREE.WebGLRenderer({alpha:true,antialias:true, preserveDrawingBuffer:true});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  host.prepend(renderer.domElement);
  const camera = new THREE.PerspectiveCamera(36, 1, .01, 1000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = false;
  const loader = new GLTFLoader();
  const hemi = new THREE.HemisphereLight(0xfff7e5, 0xb3c6b5, 2.2);
  const key = new THREE.DirectionalLight(0xffedd8, 2.6);
  key.position.set(4, 7, 4);
  const rim = new THREE.DirectionalLight(0xd3e9ff, 1.5);
  rim.position.set(-5, 3, -2);
  scene.add(hemi, key, rim);
  let root = null, ticket = 0, mode = 'pbr', loadedUrl = '';
  const bounds = new THREE.Sphere();
  let originals = new Map(), overrides = [], triangles = 0;
  function pose() {
    return {position:camera.position.toArray(), target:controls.target.toArray(), up:camera.up.toArray(),
      fov:camera.fov, shading:mode, triangles};
  }
  function render() {
    if (!host.clientWidth || !host.clientHeight) return;
    renderer.render(scene,camera);
    if (root) onPose(pose());
  }
  function resize() {
    if (!host.clientWidth || !host.clientHeight) return;
    renderer.setSize(host.clientWidth,host.clientHeight,false);
    camera.aspect=host.clientWidth/host.clientHeight;
    camera.updateProjectionMatrix();
    render();
  }
  controls.addEventListener('change', render);
  new ResizeObserver(resize).observe(host);
  function reset() {
    if (!root) return;
    resize();
    const angle = Math.atan(Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * Math.min(1,camera.aspect));
    const distance = Math.max(.001,bounds.radius) * 1.1 / Math.sin(angle);
    controls.target.copy(bounds.center);
    camera.position.copy(bounds.center).addScaledVector(new THREE.Vector3(1,.63,1.3).normalize(),distance);
    camera.near = distance / 1000;
    camera.far = distance * 100;
    controls.minDistance = distance * .035;
    controls.maxDistance = distance * 15;
    camera.updateProjectionMatrix();
    controls.update();
    render();
  }
  function shade(nextMode) {
    mode=nextMode;
    renderer.setClearColor(0x09090b, 0);
    for (const m of overrides) m.dispose();
    overrides=[];
    const cache=new Map();
    function alternate(source) {
      if (mode==='pbr') return source;
      if (cache.has(source)) return cache.get(source);
      let mat;
      if (mode==='normal') mat=new THREE.MeshNormalMaterial({side:source.side});
      else {
        mat=new THREE.MeshBasicMaterial({color:mode==='wire'?0xe4e4e7:0xf4f4f5, side:source.side,
          wireframe:mode==='wire', map:mode==='silhouette'?source.map:null, alphaMap:source.alphaMap,
          alphaTest:source.alphaTest, transparent:source.transparent, opacity:source.opacity});
        if (mode==='silhouette') mat.onBeforeCompile=shader=>{
          shader.fragmentShader=shader.fragmentShader.replace('#include <map_fragment>',
            '#include <map_fragment>\n diffuseColor.rgb = diffuse;');
        };
      }
      cache.set(source,mat);
      overrides.push(mat);
      return mat;
    }
    for (const [mesh,source] of originals) mesh.material=Array.isArray(source)?source.map(alternate):alternate(source);
    render();
  }
  function disposeScene(model) {
    const resources=new Set();
    model.traverse(object=>{
      if (object.geometry) resources.add(object.geometry);
      const materials=Array.isArray(object.material)?object.material:[object.material];
      for (const mat of materials.filter(Boolean)) {
        resources.add(mat);
        for (const value of Object.values(mat)) if (value?.isTexture) resources.add(value);
      }
      if (object.skeleton) resources.add(object.skeleton);
    });
    for (const resource of resources) resource.dispose();
  }
  function clear() {
    ticket++;
    loadedUrl='';
    if (root) {
      for (const [mesh,mat] of originals) mesh.material=mat;
      for (const m of overrides) m.dispose();
      scene.remove(root);
      disposeScene(root);
    }
    root=null; originals=new Map(); overrides=[]; triangles=0;
    render();
  }
  const pending = new Map();
  async function load(url) {
    const request = ++ticket;
    if (loadedUrl===url && root) {resize();return true;}
    // Each URL has one in-flight parse, even across A → B → A selections.
    let entry = pending.get(url);
    if (!entry) {
      entry = {promise:loader.loadAsync(url), users:0};
      pending.set(url, entry);
    }
    entry.users++;
    let gltf;
    try {
      gltf = await entry.promise;
    } finally {
      if (--entry.users === 0) pending.delete(url);
    }
    if (request !== ticket) {
      if (!entry.users && gltf.scene !== root) disposeScene(gltf.scene);
      return false;
    }
    clear();
    root=gltf.scene;
    scene.add(root);
    root.updateMatrixWorld(true);
    new THREE.Box3().setFromObject(root).getBoundingSphere(bounds);
    root.traverse(node=>{
      if (!node.isMesh) return;
      originals.set(node,node.material);
      const g=node.geometry;
      const vertices=g.index?.count ?? g.getAttribute('position').count;
      triangles+=Math.floor(vertices/3)*(node.isInstancedMesh?node.count:1);
    });
    loadedUrl=url;
    shade(mode);reset();
    return true;
  }
  shade(mode);
  return {load,reset,shade,resize,clear,pose,render,canvas:renderer.domElement,get ready(){return !!root;}};
}
