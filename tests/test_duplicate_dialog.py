from pathlib import Path
import shutil
import subprocess
import unittest


class DuplicateDialogTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node needed for report interaction test')
    def test_search_excludes_same_property_and_opens_confirmation_for_selected_ids(self):
        script=(Path(__file__).resolve().parents[1]/'templates/report-duplicates.js').read_text()
        harness=r'''
const assert=require('node:assert/strict');
class Element {
  constructor(tag) { this.tag=tag;this.children=[];this.listeners={};this.hidden=true;this.value='';this.textContent='';this.nodes={}; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children=[...nodes]; }
  addEventListener(type,fn) { this.listeners[type]=fn; }
  querySelector(selector) { return this.nodes[selector] ||= new Element('div'); }
  showModal() {this.open=true;} close() {this.open=false;} focus() {}
}
const document={body:new Element('body'),createElement:tag=>new Element(tag)};
function card(id,members,title) {
 const elem=new Element('article');elem.dataset={listingId:String(id),duplicateMembers:JSON.stringify(members),duplicateBot:'test_bot'};
 elem.querySelector('.street').textContent=title;elem.querySelector('.price').textContent='₪7000';return elem;
}
const listings=[card(1,[1,2],'שינקין 12'),card(1,[1,2],'שינקין 12'),card(3,[3,4],'<script>הרצל 5</script>')];
'''
        assertions=r'''
listings[0].querySelector('.duplicate-picker').listeners.click();
assert.equal(duplicateDialog.open,true);
duplicateSearch.value='4';duplicateSearch.listeners.input();
assert.equal(duplicateResults.children.length,1);
assert.equal(duplicateResults.children[0].textContent,'#3 · <script>הרצל 5</script> · ₪7000');
duplicateResults.children[0].listeners.click();
assert.equal(duplicateConfirm.href,'https://t.me/test_bot?start=merge_1_3');
assert.equal(duplicateConfirm.hidden,false);
duplicateSearch.value='2';duplicateSearch.listeners.input();
assert.equal(duplicateResults.children.length,0);
assert.equal(duplicateConfirm.hidden,true);
'''
        result=subprocess.run([shutil.which('node'),'-e',harness+script+assertions],text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
