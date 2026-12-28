// Original generated illustrations, packaged with each application.
@Component
export struct ReadingCharacter {
  @Prop variant: number = 0;
  @Prop compact: boolean = false;
  @State visible: boolean = false;

  aboutToAppear() {
    this.getUIContext().animateTo({ duration: 320, curve: Curve.EaseOut }, () => { this.visible = true; });
  }

  build() {
    Image(this.variant === 1 ? $r('app.media.character_boy') : this.variant === 2 ? $r('app.media.character_family') : $r('app.media.character_girl'))
      .width(this.compact ? 62 : 116).height(this.compact ? 60 : 104).objectFit(ImageFit.Contain)
      .opacity(this.visible ? 1 : 0.85)
      .translate({ x: 0, y: this.visible ? 0 : 4 })
  }
}
