/** Shared presentation for application-owned character illustrations. */
@Component
export struct CharacterFrame {
  @Prop image: Resource = $r('app.media.character_boy');
  @Prop compact: boolean = false;
  @State visible: boolean = false;

  aboutToAppear() {
    this.getUIContext().animateTo({ duration: 320, curve: Curve.EaseOut }, () => { this.visible = true; });
  }

  build() {
    Image(this.image).width(this.compact ? 62 : 116).height(this.compact ? 60 : 104).objectFit(ImageFit.Contain)
      .opacity(this.visible ? 1 : 0.85).translate({ x: 0, y: this.visible ? 0 : 4 })
  }
}
